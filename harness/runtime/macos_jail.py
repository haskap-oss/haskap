# harness/runtime/macos_jail.py
# Purpose: The macOS counterpart of harness.runtime.jail for a catalog entry: the same
#   JailSpec the entry broker builds for bubblewrap, applied as a deny-by-default Seatbelt
#   policy (harness.runtime.macos_seatbelt.profile) started by sandbox-exec as this user. No
#   root, no helper, no virtual machine.
# Used by: harness.entries.broker (_Launch.cmd on macOS), harness.entries.support (whether
#   this Mac can give the sandbox at all), tests/native_runtime/test_macos_jail.py.
#
# Seatbelt has no mounts and no namespaces, so what bubblewrap does by placing things is done
# here by naming them:
# * A bind shown at its own place ("--bind X X", "--ro-bind X X", or a named path whose link
#   leads to X) is a read (or read-write) grant on X, nothing else.
# * A bind shown somewhere else is allowed only under the places a jail makes for itself:
#   /run, /tmp and the empty home. Each of those is a private folder of this launch
#   (``scratch``), the named place a link there to the real one, and every string of the
#   command and its environment that names it rewritten to the real place (``rewrite``).
#   Anything else shown at another place (a passwd over /etc/passwd) is refused: macOS cannot
#   show it there, and it is never left out. A link ("--symlink") inside a place of the run's
#   own bound read-write where it is (its scratch home) is made there, where the program looks,
#   as bubblewrap makes it in the bound folder.
#   The jail writes in its own home and temporary folder; the folder of links standing for
#   /run is read-only in it, so nothing there can be pointed at another socket or program
#   (Linux's /run is a tmpfs of the jail's, which a program may also write: a program that
#   writes into /run itself is refused here, as it has no place to write).
# * The program is given its environment by descriptor (JailSpec.env_fd, harness.runtime
#   .env_exec, run by Haskap's own interpreter, which every policy may read), so the jail's
#   start environment holds no token, as on Linux; the working directory is reached by
#   ``/bin/sh -c`` before the program, since sandbox-exec has no --chdir.
# * A folder covered empty and read-only (``--tmpfs X --remount-ro X``: a hidden skills folder,
#   the computer's own build tools) is denied outright: it cannot be read, written or run.
#   Linux shows it empty; here it is unreadable. One that does not exist, inside a writable
#   folder, is made as an empty folder and sealed instead, so it reads empty as on Linux.
# * A sealed folder bound again read-only inside a writable one is a protected path
#   (macos_seatbelt: writes and the unlinking of every folder on the way to it denied).
# * No network ("--unshare-net", or no way out): the policy allows no socket at all. The way
#   out (jail.Forward) is a relay in the broker itself, outside the policy, on 127.0.0.1 only
#   (``LoopbackRelay``), to the same Unix socket the Linux forwarder reaches; the policy
#   allows one outbound TCP endpoint, that port on loopback, and nothing else (no DNS, no
#   other port, no LAN). A relay is never started inside the policy: Seatbelt cannot keep a
#   listener on loopback (macos_seatbelt.inherited_listener_rules), so an in-jail forwarder
#   would be free to bind every interface instead.
#   The port is this launch's own, taken free from the kernel (never Linux's fixed 18080,
#   which two jails on one Mac would both want: there is no network namespace to keep them
#   apart), and every string naming Linux's port is rewritten to it. Loopback is the Mac's
#   own, so the port is reachable by this user's other programs too: the relay therefore
#   carries a connection only when it belongs to a process of the jail itself (``owner``,
#   read from libproc), and refuses every other.
# * Other processes stay invisible (process-info and the kern.proc sysctls denied), and
#   setsid and setpgid are denied: macos_seatbelt's rules. A child posix_spawned with the
#   SETSID or SETPGROUP flag still leaves the jail's process group (Seatbelt has no rule for
#   those flags), and once its parent exits no parent-pid walk finds it. So every policy here
#   is marked (``MacJail.mark``, macos_seatbelt.mark_rules), and a pause, a resume and a stop
#   reach the jail's tree and every process under its mark (``members``,
#   harness.entries.broker._signal_tree); when the launch ends, ``MacJail.sweep`` kills every
#   process under the mark before its end is reported. Its way out (``LoopbackRelay``) carries
#   only the jail's own tree: a process that left it is refused there, never carried, as a
#   mark is a name another program of this user could copy into a policy of its own.
# Every jail built here is checked as the sandbox it must be before it is returned
# (``checked``, the macOS side of harness.runtime.confine_check.jailed).
# What has no macOS form is refused here, never approximated: a container's image as the root,
#   a transparent way out (an entry that reads the public web itself), device nodes (a GPU),
#   a file shown at a place a jail cannot make (a passwd over /etc/passwd). The broker refuses
#   the rest before it builds anything (harness.entries.needs.problem and network_problem: a
#   display, containers, a GPU, the public web, interception; and a live preview, a login
#   shell or commands checked at exec, which it names itself).

from __future__ import annotations

import contextlib
import os
import re
import socket
import sys
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import file_lock, macos_seatbelt
from harness.runtime.jail import JailSpec

SANDBOX_EXEC = macos_seatbelt.SANDBOX_EXEC
# The places a Linux jail makes for itself, mapped to folders of this launch.
JAIL_ROOTS = ("/run", "/tmp")
# The loopback port a Linux jail's forwarder listens on (harness.entries.broker.PROXY_PORT):
# here only the name to rewrite, never a port anything binds (every launch takes its own).
WANTED_PORT = 18080
# Started first in the policy: moves to the jail's working directory, then becomes the command.
_CHDIR = 'cd -- "$1" || exit 125; shift; exec "$@"'
# harness.runtime.sandbox.MARKER, named here so this module stays cheap to import.
_SANDBOX_MARKER = "HASKAP_SANDBOX"


class Unsupported(ValueError):
    """Something the jail asks for that macOS cannot give: never started without it."""


# Returns: Why this Mac cannot start a jail, or "" when it can: sandbox-exec is there and this
#   process is not itself inside a Seatbelt sandbox (macOS refuses a second policy inside one,
#   so the broker must run in Haskap's trusted supervisor, outside the run's own sandbox).
def problem() -> str:
    if sys.platform != "darwin":
        return "the macOS sandbox is only on macOS"
    if not os.access(SANDBOX_EXEC, os.X_OK):
        return f"{SANDBOX_EXEC} is not on this Mac, so no entry can be kept in a sandbox"
    if os.environ.get(_SANDBOX_MARKER):
        return ("this process is already inside a macOS sandbox, and macOS applies no second "
                "policy inside one: the entry broker runs in Haskap's supervisor, outside it")
    return ""


# Returns: pid to its row (harness.runtime.macos_process.stat: ppid, pgrp, start time) for
#   ``root`` and every process below it on this Mac: each descendant, and every process left in
#   ``root``'s own process group (setsid and setpgid are denied, so a descendant whose parent
#   died is found while it stays in the group; one spawned out of it is found by its mark
#   only: ``members``). {} where there is no root.
def process_tree(root: int) -> dict[int, dict]:
    from harness.runtime import macos_process

    rows = macos_process.table()
    if root not in rows:
        return {}
    kids: dict[int, list[int]] = {}
    for pid, row in rows.items():
        kids.setdefault(int(row["ppid"]), []).append(pid)
    out: dict[int, dict] = {}
    todo = [root]
    while todo:
        pid = todo.pop()
        if pid in out:
            continue
        out[pid] = rows[pid]
        todo += [k for k in kids.get(pid, ()) if k in rows]
    for pid, row in rows.items():
        if int(row["pgrp"]) == root:
            out.setdefault(pid, row)
    return out


# Returns: pid to its row for every live process under the policy marked ``mark`` (the jail's
#   own, wherever its group or parent went: macos_process.jail_members); {} off macOS or
#   without a mark.
def members(mark: str) -> dict[int, dict]:
    if sys.platform != "darwin" or not mark:
        return {}
    from harness.runtime import macos_process

    return macos_process.jail_members(mark)


# Returns: Whether the loopback connection from port ``peer_port`` to ``local_port`` is held by
#   a process of the jail ``owner`` leads (``process_tree``), read from libproc
#   (harness.runtime.macos_sockets). False off macOS and when nothing can be read: a connection
#   that cannot be shown to be the jail's is not carried.
def peer_in_jail(owner: int, peer_port: int, local_port: int) -> bool:
    from harness.runtime import macos_sockets

    for pid in process_tree(owner):
        for row in macos_sockets.tcp_sockets(pid):
            if row["local"][1] == peer_port and row["remote"][1] == local_port:
                return True
    return False


# A relay on 127.0.0.1 to Unix socket ``target``: each connection made to it is carried to a
# new connection to the socket, both ways, until either side closes. It runs in the broker
# (trusted, outside every policy); only loopback is ever bound, on a port of this launch's own
# (``port`` 0, the default).
#
# ``owner``, once set to the pid the jail's own command leads, is the only process tree whose
# connections are carried: loopback is the whole Mac's, so another program of this user could
# otherwise reach the way out. A connection that cannot be shown to be the jail's is closed
# (and counted in ``refused``, with one line on stderr). While ``owner`` is None nothing is
# checked: that is the browser relay's gate, whose client is Chrome in a policy of its own.
class LoopbackRelay:

    # How long a connection waits for the broker to name the jail it started (it names it as
    # soon as the process exists, before anything in the jail can connect).
    OWNER_WAIT = 5.0

    def __init__(self, target: Path, *, port: int = 0, owner: int | None = None,
                 awaits_owner: bool = False, verify=None) -> None:
        self.target = str(target)
        self.owner = owner
        self.refused = 0
        self._awaits = bool(awaits_owner or owner is not None)
        self._verify = verify
        self._told = False
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._srv.bind(("127.0.0.1", port))
        except OSError:
            # Taken (another entry's relay, or another program): any free port.
            self._srv.bind(("127.0.0.1", 0))
        self.port = self._srv.getsockname()[1]
        self._srv.listen(64)
        self._closed = threading.Event()
        self._conns: set[socket.socket] = set()
        self._lock = threading.Lock()
        self._owned = threading.Event()
        if owner is not None:
            self._owned.set()
        threading.Thread(target=self._accept, daemon=True, name="haskap-mac-relay").start()

    # The jail this relay serves: its connections only, from now on.
    def owned_by(self, pid: int) -> None:
        self.owner = int(pid)
        self._owned.set()

    # Carries any connection from this Mac's loopback: only for a caller that starts the jail
    # itself, where no process of it can be recognised (harness.entries.broker.command, used
    # by Haskap's own checks; never a launch the broker starts).
    def open_to_this_mac(self) -> None:
        self._awaits = False
        self._owned.set()

    def _accept(self) -> None:
        while not self._closed.is_set():
            try:
                c, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._carry, args=(c,), daemon=True).start()

    # Whether connection ``c`` is the jail's own (``owner``); True for a relay that waits for
    #   no jail (``awaits_owner`` false: the browser relay's gate, whose client is Chrome in a
    #   policy of its own).
    def _mine(self, c: socket.socket) -> bool:
        if not self._awaits:
            return True
        if self.owner is None and not self._owned.wait(self.OWNER_WAIT):
            return False
        try:
            peer = c.getpeername()[1]
        except OSError:
            return False
        verify = self._verify or peer_in_jail
        for attempt in range(3):
            if attempt:
                self._closed.wait(0.02)
            # A reading that fails is not a jail's connection: it is tried again, then refused.
            with contextlib.suppress(Exception):
                if verify(self.owner, peer, self.port):
                    return True
        return False

    def _carry(self, c: socket.socket) -> None:
        if not self._mine(c):
            self.refused += 1
            if not self._told:
                self._told = True
                print(f"haskap: a connection to the entry's way out on 127.0.0.1:{self.port} "
                      "was not from its sandbox and was refused", file=sys.stderr)
            with contextlib.suppress(OSError):
                c.shutdown(socket.SHUT_RDWR)
            c.close()
            return
        u = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            u.connect(self.target)
        except OSError:
            c.close()
            u.close()
            return
        with self._lock:
            if self._closed.is_set():
                c.close()
                u.close()
                return
            self._conns |= {c, u}

        def pump(a: socket.socket, b: socket.socket) -> None:
            try:
                while chunk := a.recv(1 << 16):
                    b.sendall(chunk)
            except OSError:
                pass
            finally:
                with contextlib.suppress(OSError):
                    b.shutdown(socket.SHUT_WR)

        t = threading.Thread(target=pump, args=(u, c), daemon=True)
        t.start()
        pump(c, u)
        t.join()
        with self._lock:
            self._conns -= {c, u}
        c.close()
        u.close()

    # Stops listening and ends every connection still open.
    def close(self) -> None:
        self._closed.set()
        with contextlib.suppress(OSError):
            self._srv.shutdown(socket.SHUT_RDWR)
        self._srv.close()
        with self._lock:
            conns, self._conns = list(self._conns), set()
        for s in conns:
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)
            s.close()


# One jail as started on this Mac: the command (sandbox-exec, its policy, the command behind
# it), its private folders, the strings rewritten in its command and environment, and its
# relay. ``close`` ends the relay and removes the private folders.
@dataclass
class MacJail:

    argv: list[str]
    policy: str
    scratch: Path
    aliases: list[tuple[str, str]] = field(default_factory=list)
    relay: LoopbackRelay | None = None
    # What the jail's own groups set ("--setenv"), rewritten; never over the program's own.
    setenv: dict[str, str] = field(default_factory=dict)
    # Its policy's mark (macos_seatbelt.mark_rules): what finds every process of it.
    mark: str = ""
    # What ``sweep`` could not end (none, unless the kernel refused a kill).
    left_running: list[int] = field(default_factory=list)

    # Kills every process under this jail's mark until none is left (macos_process.sweep):
    #   nothing of a launch outlives it. Returns: the pids still running, [] off macOS.
    def sweep(self) -> list[int]:
        if sys.platform != "darwin" or not self.mark:
            return []
        from harness.runtime import macos_process

        self.left_running = macos_process.sweep(self.mark)
        return self.left_running

    # Returns: ``value`` with every named place a jail shows elsewhere (``aliases``, the
    #   longest first) replaced by where it really is on this Mac.
    def rewrite(self, value: str) -> str:
        return _rewrite(value, self.aliases)

    # Returns: ``env`` with every value rewritten (``rewrite``), and, where it names neither
    #   itself, the jail's own empty home and temporary folder: on Linux the jail's $HOME is an
    #   empty tmpfs and /tmp its own, so a program that sets neither still lands in them; here
    #   the real home is not readable at all, so the empty one is named.
    def rewrite_env(self, env: dict[str, str]) -> dict[str, str]:
        out = {k: self.rewrite(v) for k, v in env.items()}
        for k, v in self.setenv.items():
            out.setdefault(k, v)
        out.setdefault("HOME", str(self.scratch / "home"))
        out.setdefault("TMPDIR", str(self.scratch / "tmp"))
        return out

    # Ends every process still under its mark, then its relay and its private folders.
    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.sweep()
        if self.relay is not None:
            self.relay.close()
            self.relay = None
        file_lock.rmtree(self.scratch, ignore_errors=True)


_BEFORE = r"(?:(?<=^)|(?<=[=:,;\s\"'(\[])|(?<=://))"
_AFTER = r"(?=$|[/:,;\s\"')\]])"


def _rewrite(value: str, aliases: list[tuple[str, str]]) -> str:
    if not aliases or "/" not in value and "127.0.0.1" not in value and "localhost" not in value:
        return value
    pattern = re.compile(_BEFORE + "(" + "|".join(re.escape(k) for k, _v in aliases) + ")"
                         + _AFTER)
    table = dict(aliases)
    return pattern.sub(lambda m: table[m.group(1)], value)


def _under(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip("/") + "/")


# Checks a jail built here as the sandbox it must be, as harness.runtime.confine_check.jailed
# checks a bubblewrap one: sandbox-exec starts it, its policy denies by default, other
# processes are invisible, it cannot call setsid or setpgid, it is marked, nothing of the real home or the
# whole root is granted, and its own empty home is the writable place it gets.
# Returns: ``argv`` unchanged when every check passes.
# Errors: confine_check.ConfinementRefused("runtime", ...) naming what is wrong (nothing runs).
def checked(argv: list[str], policy: str, home: str, scratch: Path,
            mark: str | None = None) -> list[str]:
    found: list[str] = []
    if not argv or os.path.basename(argv[0]) != os.path.basename(SANDBOX_EXEC):
        found.append(f"it would start {argv[0] if argv else 'nothing'!r}, not sandbox-exec")
    lines = policy.splitlines()
    if "(deny default)" not in lines:
        found.append("its policy does not deny by default")
    for rule in macos_seatbelt.PROCESS_INFO_RULES:
        if rule not in lines:
            found.append("its policy does not hide other processes")
            break
    for number, what in ((147, "setsid"), (82, "setpgid")):
        if f"(deny syscall-unix (syscall-number {number}))" not in lines:
            found.append(f"its policy would let it leave its process group ({what})")
    if mark is not None and macos_seatbelt.policy_mark(policy) != mark:
        found.append("its policy does not carry its mark, so a process that left its group "
                      "could outlive it")
    for grant in (home, "/"):
        if f'(allow file-read* (subpath "{grant}"))' in lines or \
                f'(allow file-write* (subpath "{grant}"))' in lines:
            found.append(f"its policy grants {grant}, which no entry's jail may have")
    if f'(allow file-write* (subpath "{scratch / "home"}"))' not in lines:
        found.append("its own empty home is not writable in it")
    if f'(allow file-write* (subpath "{scratch / "run"}"))' in lines:
        found.append("it could change the links that stand for the places it is shown")
    if found:
        from harness.runtime.confine_check import ConfinementRefused

        raise ConfinementRefused("runtime", found)
    return argv


# Returns: The jail ``layout`` describes for ``inner`` on this Mac (MacJail): its policy, its
#   private folders made in ``scratch_parent`` (default the system's temporary folder), its
#   relay started for its way out. ``home`` is the home the jail hides (default this user's).
#   ``endpoints`` are loopback endpoints ("127.0.0.1:PORT") its policy allows besides its way
#   out, each a service of Haskap's own already listening (the browser relay's, which cannot
#   be a bound socket here: harness.runtime.browser_relay.BrowserService.address).
# Errors: Unsupported for what macOS cannot give (nothing is left made or started).
def build(layout: JailSpec, inner: Sequence[str], *, home: str | None = None,
          scratch_parent: str | None = None, relay: bool = True,
          endpoints: Sequence[str] = (), sandbox_exec: str = SANDBOX_EXEC) -> MacJail:
    if layout.root is not None:
        raise Unsupported("a container's image as the jail's root has no macOS sandbox yet")
    if layout.forward is not None and (layout.forward.transparent
                                       or layout.forward.intercept is not None):
        raise Unsupported("reaching the public web through the jail's own network needs a "
                          "network namespace, which macOS does not have")
    for endpoint in endpoints:
        if not re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{0,4}", str(endpoint)):
            raise Unsupported(f"{endpoint} is not a loopback endpoint this jail can be given")
    home = os.path.realpath(home or os.path.expanduser("~"))
    # Short (a Unix socket's path is at most 104 bytes here), owner-only.
    scratch = Path(tempfile.mkdtemp(prefix="hxj-", dir=scratch_parent or "/tmp")).resolve()
    try:
        return _build(layout, inner, home, scratch, relay, sandbox_exec, tuple(endpoints))
    except BaseException:
        file_lock.rmtree(scratch, ignore_errors=True)
        raise


# Every jail ``argv`` made (never ``build``, which the caller closes itself): closed at exit.
_kept: list[MacJail] = []


# Returns: What runs ``inner`` in the jail ``layout`` describes on this Mac, as
#   harness.runtime.jail.argv returns a bubblewrap command line on Linux: the sandbox-exec
#   command alone, for a caller that wants nothing else of it. Its private folders and relay
#   are closed when this process ends; a caller that starts many jails, or needs the
#   rewritten environment of its program, uses ``build``.
# Errors: ``missing`` (as given) when this Mac cannot sandbox at all, so nothing ever runs
#   unconfined; Unsupported for what macOS cannot give.
def argv(layout: JailSpec, inner: Sequence[str], *, missing: Exception) -> list[str]:
    if problem():
        raise missing
    made = build(layout, inner)
    _kept.append(made)
    if len(_kept) == 1:
        import atexit

        atexit.register(_close_kept)
    return list(made.argv)


def _close_kept() -> None:
    while _kept:
        with contextlib.suppress(Exception):
            _kept.pop().close()


def _build(layout: JailSpec, inner: Sequence[str], home: str, scratch: Path, relay: bool,
           sandbox_exec: str, endpoints: tuple[str, ...] = ()) -> MacJail:
    roots = {"/run": scratch / "run", "/tmp": scratch / "tmp", home: scratch / "home"}
    for d in roots.values():
        d.mkdir(mode=0o700)
    # What the jail may write of its own places: its empty home and its temporary folder, never
    # the folder holding the links that stand for the places it is shown elsewhere (its /run),
    # which it therefore cannot point anywhere else.
    own = [str(roots["/tmp"]), str(roots[home])]
    readable: list[str] = [str(roots["/run"])]
    writable: list[str] = list(own)
    denied: list[str] = []
    sealed: list[str] = []
    sockets: list[str] = []
    no_exec: list[str] = []
    env: dict[str, str] = {}
    # Named place -> real place, for the rewrite (identity for one shown at its own place, so
    # a longer named place is never taken for the home or /tmp around it).
    aliases: dict[str, str] = {}
    links: list[tuple[Path, str]] = []
    dirs: list[Path] = []
    net = True

    def mapped(named: str) -> Path:
        for root, private in sorted(roots.items(), key=lambda r: -len(r[0])):
            if _under(named, root):
                return private / os.path.relpath(named, root)
        raise Unsupported(f"macOS cannot show anything at {named}: a jail here shows other "
                          "places only under /run, /tmp and its empty home")

    def bind(real: str, named: str, write: bool) -> None:
        real = os.path.realpath(real)
        if os.path.realpath(named) == real:
            aliases.setdefault(named, named)
            aliases.setdefault(real, real)
        else:
            links.append((mapped(named), real))
            aliases[named] = real
            aliases.setdefault(real, real)
        try:
            is_sock = os.path.exists(real) and not os.path.isdir(real) and \
                (os.stat(real).st_mode & 0o170000) == 0o140000
        except OSError:
            is_sock = False
        if is_sock:
            # Where it really is: a policy's own paths are the resolved ones (macos_seatbelt
            # realpaths every grant), and the link in the jail's /run leads there and cannot
            # be pointed anywhere else (that folder is not writable in the jail).
            sockets.append(real)
        (writable if write else readable).append(real)

    groups = list(layout.mounts)
    i = 0
    while i < len(groups):
        g = tuple(str(x) for x in groups[i])
        op = g[0]
        if op in ("--bind-try", "--ro-bind-try") and len(g) == 3:
            # Bound when it is there, left out when it is not, as bubblewrap's -try does.
            if os.path.exists(g[1]):
                groups[i] = (op[:-len("-try")], g[1], g[2])
                continue
        elif op in ("--bind", "--ro-bind") and len(g) == 3:
            if g[1] == "/dev/null" and op == "--ro-bind":
                # A program covered by an empty device: it is not there for the jail.
                denied.append(g[2])
                no_exec.append(os.path.realpath(g[2]))
            else:
                if op == "--ro-bind" and any(_under(os.path.realpath(g[1]), w)
                                             for w in writable if w not in own):
                    # Bound again read-only inside a writable bind: sealed.
                    sealed.append(os.path.realpath(g[1]))
                bind(g[1], g[2], op == "--bind")
        elif op == "--tmpfs" and len(g) == 2:
            nxt = tuple(str(x) for x in groups[i + 1]) if i + 1 < len(groups) else ()
            if nxt == ("--remount-ro", g[1]):
                parent = os.path.dirname(g[1])
                if (not os.path.lexists(g[1]) and os.path.isdir(parent)
                        and not os.path.islink(parent)
                        and any(_under(os.path.realpath(g[1]), w) for w in writable)):
                    # Hidden, but not there, in a writable folder: made empty and sealed, so
                    # it reads as an empty folder as on Linux (a program that lists it is
                    # not refused) and nothing can be put in it.
                    os.mkdir(g[1], mode=0o700)
                    if not any(_under(os.path.realpath(g[1]), w) for w in writable):
                        raise Unsupported(f"{g[1]} moved out of its writable folder")
                    sealed.append(os.path.realpath(g[1]))
                else:
                    # Covered empty and read-only (hidden): denied outright.
                    denied.append(g[1])
                    no_exec.append(os.path.realpath(g[1]))
                i += 1
            elif any(_under(g[1], r) for r in roots):
                dirs.append(mapped(g[1]))
            else:
                raise Unsupported(f"macOS cannot make an empty folder at {g[1]}")
        elif op == "--remount-ro":
            pass  # what is not granted is not writable
        elif op == "--symlink" and len(g) == 3:
            # (The folder it is in resolved, not the link itself: a link made there by an
            # earlier launch would lead elsewhere.)
            at = os.path.join(os.path.realpath(os.path.dirname(g[2])), os.path.basename(g[2]))
            if any(_under(at, w) for w in writable if w not in own):
                # Inside a place of the run's own shown where it is (its scratch home, bound
                # read-write at its own path): made there, where the program looks, as
                # bubblewrap makes it in the bound folder. (Mapped, it would land in the jail's
                # empty home, under a path the program never names.)
                links.append((Path(at), g[1]))
            else:
                links.append((mapped(g[2]), g[1]))
        elif op == "--dir" and len(g) == 2:
            dirs.append(mapped(g[1]))
        elif op == "--setenv" and len(g) == 3:
            env[g[1]] = g[2]
        elif op == "--unshare-net" and len(g) == 1:
            net = False
        else:
            raise Unsupported(f"the jail asks for {' '.join(g[:1])}, which has no macOS "
                              "sandbox form" + (" (a device: the GPU)" if op == "--dev-bind"
                                                else ""))
        i += 1
    for root, private in roots.items():
        aliases.setdefault(root, str(private))
    # The fixed system places every policy may read are shown where they are.
    for p in macos_seatbelt.default_readable():
        aliases.setdefault(p, p)
    run_relay = None
    if layout.forward is not None and net and layout.forward.ca is not None:
        # The relay itself is the broker's: the jail never reaches the Unix socket behind it.
        readable.append(os.path.realpath(layout.forward.ca))
    try:
        for d in dirs:
            d.mkdir(parents=True, exist_ok=True)
        for at, target in links:
            at.parent.mkdir(parents=True, exist_ok=True)
            if at.is_symlink() or at.exists():
                # Two groups naming the same place: the later one, as the later mount wins
                # on Linux.
                at.unlink()
            os.symlink(target, at)
        if layout.forward is not None and net and relay:
            # This launch's own port, free from the kernel: two jails on one Mac share its
            # loopback, so Linux's fixed port is a name here, never a port to bind. Its
            # connections are the jail's own, once the caller names the process it started
            # (LoopbackRelay.owned_by, harness.entries.broker).
            run_relay = LoopbackRelay(layout.forward.socket, awaits_owner=True)
        if run_relay is not None:
            for host in ("127.0.0.1", "localhost"):
                aliases[f"{host}:{layout.forward.port}"] = f"{host}:{run_relay.port}"
        ordered = sorted(aliases.items(), key=lambda kv: -len(kv[0]))
        chdir = _rewrite(str(layout.chdir), ordered)
        if not any(_under(os.path.realpath(chdir), p) for p in [*readable, *writable]):
            raise Unsupported(f"its working directory {layout.chdir} is not one it may use")
        # Its way out's port, and the services of Haskap's own it was given besides (the
        # browser relay's): every other address, port and name lookup stays denied.
        apps = [f"127.0.0.1:{run_relay.port}"] if run_relay is not None else []
        apps += [e for e in endpoints if e not in apps]
        try:
            mark = macos_seatbelt.new_mark()
            policy = macos_seatbelt.profile(
                writable, readable=readable, denied=denied, protected=sealed,
                sockets=list(dict.fromkeys(sockets)),
                net="app" if apps else "none", app=tuple(apps), mark=mark)
        except (ValueError, OSError) as exc:
            raise Unsupported(f"its sandbox could not be written: {exc}") from exc
        grants = list(getattr(layout, "mac_grants", ()) or ())
        if run_relay is not None and "tls-trust" not in grants:
            # A jail with a way out (its proxy relay) may verify certificates itself: Go's
            # crypto/x509 asks the trust daemons and reads no CA bundle on macOS.
            grants.append("tls-trust")
        for name in grants:
            base, _, suffix = name.partition(":")
            grant = macos_seatbelt.NAMED_GRANTS.get(base)
            if grant is None or (suffix and base != "apple-devices"):
                raise Unsupported(f"macOS has no grant named {name!r}")
            if base == "apple-devices":
                # Its own temporary and cache folders, named after the colon
                # ("apple-devices:<suffix>", the run's macos_seatbelt.RUN_DIRS_ENV).
                try:
                    grant = macos_seatbelt.apple_devices_grant(suffix)
                except ValueError as exc:
                    raise Unsupported(str(exc)) from exc
            policy += "\n" + grant.strip()
        if no_exec:
            policy += "\n" + "\n".join(
                "(deny process-exec " + macos_seatbelt._path(p) + ")"
                for p in dict.fromkeys(no_exec))
        run = [_rewrite(str(a), ordered) for a in inner]
        if layout.env_fd is not None:
            from harness.runtime import env_exec

            run = [sys.executable, "-I", env_exec.__file__, str(layout.env_fd), "--", *run]
        argv = [sandbox_exec, "-p", policy, "/bin/sh", "-c", _CHDIR, "haskap-jail", chdir,
                *run]
        # layout.root_ro ("--remount-ro /" on Linux) needs nothing here: a deny-by-default
        # policy grants no write anywhere but the places named above.
        checked(argv, policy, home, scratch, mark)
        return MacJail(argv=argv, policy=policy, scratch=scratch, aliases=ordered,
                       relay=run_relay, mark=mark,
                       setenv={k: _rewrite(v, ordered) for k, v in env.items()})
    except BaseException:
        if run_relay is not None:
            run_relay.close()
        raise
