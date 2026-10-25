# harness/runtime/sealed_net.py
# Purpose: One private network namespace per security-testing run that holds only the started application and the testing terminals.
# Used by: harness.specialists.browser (SealedTarget, worker_argv sealed mode); run as a
#   program by itself (--hold the namespace, --join it before a command).
# A sealed target is a new network namespace, created on the supervisor side (a process in
# a run's own sandbox cannot make a namespace), that has a loopback interface and no route
# anywhere else: no internet, no host loopback (so Haskap's own ports and any other host
# service are unreachable), no LAN and no DNS. The application Haskap starts and the confined
# terminals of the testing role join it, so a terminal reaches only the application, and the
# application reaches only the terminals; a program inside cannot leave the computer or touch
# a service outside this namespace.
# The holder is a fresh single-threaded process (unshare needs one) that unshares a new user
# and network namespace, maps this user to root in it (the only unprivileged way to gain
# CAP_NET_ADMIN and bring loopback up), brings loopback up, says it is ready, and then holds
# the namespaces open until its input closes or it is killed. A joiner enters the holder's
# user namespace (gaining the capability to switch network namespace) and then its network
# namespace, before it execs the command (bubblewrap for the application, confine.py for a
# terminal); the command keeps the joined namespace, children included. bubblewrap here has
# no --netns, so a join wrapper (setns), not bubblewrap, enters the namespace.
# Fail closed: a namespace that cannot be created or joined raises SealedNetUnavailable or
# exits 126 without running the command, which callers turn into a refusal at Start.
# Standard library only, loaded and run by file path with -I -S: the join runs before any
# confinement, so it must import nothing a workspace could supply.

from __future__ import annotations

import ctypes
import os
import signal
import socket
import struct
import subprocess
import sys
from pathlib import Path

_CLONE_NEWUSER = 0x10000000
_CLONE_NEWNET = 0x40000000
_PR_SET_PDEATHSIG = 1
# ioctl requests and the interface flag for bringing loopback up without the `ip` tool.
_SIOCGIFFLAGS, _SIOCSIFFLAGS, _IFF_UP = 0x8913, 0x8914, 0x1
SELF = Path(__file__).resolve()
# Started isolated and without site, as confine.py is: nothing on an import path the
# environment controls runs before the namespace is joined.
PYTHON_FLAGS = ("-I", "-S")
# The holder writes this line to its output once the namespace is ready to join.
READY = b"HASKAP-SEALED-READY"

_libc = ctypes.CDLL(None, use_errno=True)


# Raised when a sealed network namespace cannot be created (the holder did not come up).
# Callers refuse at Start rather than run a security test without containment.
class SealedNetUnavailable(RuntimeError):
    pass


# Brings the loopback interface up in this process's network namespace by ioctl (CAP_NET_ADMIN
# in the namespace's user namespace is held: the holder mapped this user to root).
# Errors: OSError when the ioctl is refused.
def _lo_up() -> None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        import fcntl

        flags = struct.unpack("16sh", fcntl.ioctl(s, _SIOCGIFFLAGS,
                                                   struct.pack("16sh", b"lo", 0)))[1]
        fcntl.ioctl(s, _SIOCSIFFLAGS, struct.pack("16sh", b"lo", flags | _IFF_UP))
    finally:
        s.close()


# The holder program (python -I -S sealed_net.py --hold): unshares a new user and network
# namespace, maps this user to root in it, brings loopback up, writes READY, and holds the
# namespaces open until its standard input closes (teardown) or it is killed.
# Returns: 1 when the namespace cannot be set up (nothing is held); 0 at a clean teardown.
# Side effects: dies with its parent (PR_SET_PDEATHSIG), so an abandoned holder leaves no
#   namespace behind.
def _hold() -> int:
    _libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    uid, gid = os.getuid(), os.getgid()
    if _libc.unshare(_CLONE_NEWUSER | _CLONE_NEWNET) != 0:
        os.write(2, b"sealed-net: unshare: " + os.strerror(ctypes.get_errno()).encode() + b"\n")
        return 1
    try:
        Path("/proc/self/uid_map").write_text(f"0 {uid} 1")
        Path("/proc/self/setgroups").write_text("deny")
        Path("/proc/self/gid_map").write_text(f"0 {gid} 1")
        _lo_up()
    except OSError as exc:
        os.write(2, f"sealed-net: namespace setup: {exc}\n".encode())
        return 1
    os.write(1, READY + b"\n")
    # Hold the namespaces open: the inode lives while this process (or a joined
    # one) is in it. A closed input or a signal ends the hold.
    try:
        while os.read(0, 1):
            pass
    except OSError:
        pass
    return 0


# The join program (python -I -S sealed_net.py --join USER NET -- COMMAND ARGS...): enters the
# holder's user namespace and then its network namespace, then execs the command, which keeps
# the namespace (and so do its children).
# Returns: 126 when a namespace cannot be opened or joined (nothing is run); 127 when the
#   command cannot be executed.
def _join(user_ns: str, net_ns: str, argv: list[str]) -> int:
    for path, flag in ((user_ns, _CLONE_NEWUSER), (net_ns, _CLONE_NEWNET)):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
        except OSError as exc:
            os.write(2, f"sealed-net: cannot open {path}: {exc}\n".encode())
            return 126
        rc = _libc.setns(fd, flag)
        err = ctypes.get_errno()
        os.close(fd)
        if rc != 0:
            os.write(2, f"sealed-net: cannot join {path}: {os.strerror(err)}\n".encode())
            return 126
    try:
        os.execvp(argv[0], argv)
    except OSError as exc:
        os.write(2, f"sealed-net: could not run {argv[0]!r}: {exc}\n".encode())
    return 127


# A sealed network namespace, created on the supervisor side and held open by a child process.
# The application and the testing terminals join it (join); it is torn down on close with no
# process or namespace left.
class SealedNet:

    # Starts the holder and waits until it says the namespace is ready.
    # Errors: SealedNetUnavailable when the holder does not come up (user namespaces
    #   disabled, an unshare refused, loopback could not be brought up).
    # Side effects: Starts the holder in its own session; records the network namespace's
    #   inode for a teardown check.
    def __init__(self) -> None:
        # subprocess_env strips the orchestrator's credentials, so the holder (and the
        # namespace its joined processes share) never carries the owner's keys. Imported here,
        # not at module load: the --hold and --join entrypoints run by file path with -I -S and
        # must import nothing a workspace could supply.
        from harness.runtime.run_env import subprocess_env

        self._proc = subprocess.Popen(
            [sys.executable, *PYTHON_FLAGS, str(SELF), "--hold"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True, env=subprocess_env())
        line = (self._proc.stdout.readline() or b"").strip()
        if line != READY:
            why = (self._proc.stderr.read() or b"").decode(errors="replace").strip()
            self.close()
            raise SealedNetUnavailable(
                "a sealed network namespace could not be created"
                + (f": {why}" if why else "; unprivileged user namespaces may be disabled"))
        self.pid = self._proc.pid
        self.user_ns = f"/proc/{self.pid}/ns/user"
        self.net_ns = f"/proc/{self.pid}/ns/net"
        try:
            self.net_inode = os.stat(self.net_ns).st_ino
        except OSError:
            self.net_inode = 0

    # Returns: argv wrapped so that it first joins this namespace (the join program) and then
    #   runs as given. The application's bubblewrap and a terminal's confine.py are wrapped
    #   this way; both keep the namespace.
    def join(self, argv: list[str]) -> list[str]:
        return [sys.executable, *PYTHON_FLAGS, str(SELF), "--join",
                self.user_ns, self.net_ns, "--", *argv]

    # Whether the holder is still running (the namespace still exists).
    def alive(self) -> bool:
        return self._proc.poll() is None

    # Tears the namespace down: closes the holder's input (a clean end), then kills its
    # session and reaps it. The namespace's inode is freed once every joined process has also
    # ended (the caller ends the application and the terminals first).
    def close(self) -> None:
        proc = self._proc
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                try:
                    proc.kill()
                except OSError:
                    pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


# Whether a sealed network namespace can be made on this host.
# Returns: (True, "") when a trial holder comes up and is torn down; (False, why) otherwise,
#   so a caller can refuse at Start with a reason a person can act on.
# Side effects: Starts and stops a trial holder.
def available() -> tuple[bool, str]:
    if not sys.platform.startswith("linux"):
        return False, "a sealed target uses Linux namespaces; this platform is not Linux"
    try:
        net = SealedNet()
    except SealedNetUnavailable as exc:
        return False, str(exc)
    net.close()
    return True, ""


# The program: --hold the namespace, or --join it before a command.
def main(argv: list[str]) -> int:
    if argv[:1] == ["--hold"]:
        return _hold()
    if argv[:1] == ["--join"]:
        rest = argv[1:]
        if "--" not in rest or rest.index("--") < 2:
            os.write(2, b"sealed-net: --join USER NET -- COMMAND ...\n")
            return 126
        cut = rest.index("--")
        user_ns, net_ns = rest[0], rest[1]
        command = rest[cut + 1:]
        if not command:
            os.write(2, b"sealed-net: no command after --\n")
            return 126
        return _join(user_ns, net_ns, command)
    os.write(2, b"sealed-net: expected --hold or --join\n")
    return 126


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
