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
#   show it there, and it is never left out.
# * A folder covered empty and read-only (``--tmpfs X --remount-ro X``: a hidden skills folder,
#   the computer's own build tools) is denied outright: it cannot be read, written or run.
#   Linux shows it empty; here it is unreadable.
# * A sealed folder bound again read-only inside a writable one is a protected path
#   (macos_seatbelt: writes and the unlinking of every folder on the way to it denied).
# * No network ("--unshare-net", or no way out): the policy allows no socket at all. The way
#   out (jail.Forward) is a relay in the broker itself, outside the policy, on 127.0.0.1 only
#   (``LoopbackRelay``), to the same Unix socket the Linux forwarder reaches; the policy
#   allows one outbound TCP endpoint, that port on loopback, and nothing else (no DNS, no
#   other port, no LAN). A relay is never started inside the policy: Seatbelt cannot keep a
#   listener on loopback (macos_seatbelt.inherited_listener_rules).
# * Other processes stay invisible (process-info and the kern.proc sysctls denied), and the
#   jail cannot leave its process group (setsid and setpgid denied): macos_seatbelt's rules.
# What has no macOS form is refused here, never approximated: a container's image as the root,
#   a transparent way out (an entry that reads the public web itself), device nodes (a GPU).

from __future__ import annotations

import contextlib
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import macos_seatbelt
from harness.runtime.jail import JailSpec

SANDBOX_EXEC = macos_seatbelt.SANDBOX_EXEC
# The places a Linux jail makes for itself, mapped to folders of this launch.
JAIL_ROOTS = ("/run", "/tmp")
# The loopback port an entry's tools are told to use (harness.entries.broker.PROXY_PORT);
# the relay takes it when it is free, else any other, and the command is rewritten to match.
WANTED_PORT = 18080
# Started first in the policy: moves to the jail's working directory, then becomes the command.
_CHDIR = 'cd -- "$1" || exit 125; shift; exec "$@"'


class Unsupported(ValueError):
    """Something the jail asks for that macOS cannot give: never started without it."""


# Returns: Why this Mac cannot start a jail, or "" when it can (sandbox-exec is there).
def problem() -> str:
    if sys.platform != "darwin":
        return "the macOS sandbox is only on macOS"
    if not os.access(SANDBOX_EXEC, os.X_OK):
        return f"{SANDBOX_EXEC} is not on this Mac, so no entry can be kept in a sandbox"
    return ""


# A relay on 127.0.0.1 to Unix socket ``target``: each connection made to it is carried to a
# new connection to the socket, both ways, until either side closes. It runs in the broker
# (trusted, outside every policy); only loopback is ever bound.
class LoopbackRelay:

    def __init__(self, target: Path, *, port: int = WANTED_PORT) -> None:
        self.target = str(target)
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
        threading.Thread(target=self._accept, daemon=True, name="haskap-mac-relay").start()

    def _accept(self) -> None:
        while not self._closed.is_set():
            try:
                c, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._carry, args=(c,), daemon=True).start()

    def _carry(self, c: socket.socket) -> None:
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

    # Returns: ``value`` with every named place a jail shows elsewhere (``aliases``, the
    #   longest first) replaced by where it really is on this Mac.
    def rewrite(self, value: str) -> str:
        return _rewrite(value, self.aliases)

    # Returns: ``env`` with every value rewritten (``rewrite``), and TMPDIR the jail's own.
    def rewrite_env(self, env: dict[str, str]) -> dict[str, str]:
        out = {k: self.rewrite(v) for k, v in env.items()}
        for k, v in self.setenv.items():
            out.setdefault(k, v)
        out["TMPDIR"] = str(self.scratch / "tmp")
        return out

    def close(self) -> None:
        if self.relay is not None:
            self.relay.close()
            self.relay = None
        shutil.rmtree(self.scratch, ignore_errors=True)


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


# Returns: The jail ``layout`` describes for ``inner`` on this Mac (MacJail): its policy, its
#   private folders made in ``scratch_parent`` (default the system's temporary folder), its
#   relay started for its way out. ``home`` is the home the jail hides (default this user's).
# Errors: Unsupported for what macOS cannot give (nothing is left made or started).
def build(layout: JailSpec, inner: Sequence[str], *, home: str | None = None,
          scratch_parent: str | None = None, relay: bool = True,
          sandbox_exec: str = SANDBOX_EXEC) -> MacJail:
    if layout.root is not None:
        raise Unsupported("a container's image as the jail's root has no macOS sandbox yet")
    if layout.forward is not None and (layout.forward.transparent
                                       or layout.forward.intercept is not None):
        raise Unsupported("reaching the public web through the jail's own network needs a "
                          "network namespace, which macOS does not have")
    home = os.path.realpath(home or os.path.expanduser("~"))
    # Short (a Unix socket's path is at most 104 bytes here), owner-only.
    scratch = Path(tempfile.mkdtemp(prefix="hxj-", dir=scratch_parent or "/tmp")).resolve()
    try:
        return _build(layout, inner, home, scratch, relay, sandbox_exec)
    except BaseException:
        shutil.rmtree(scratch, ignore_errors=True)
        raise


def _build(layout: JailSpec, inner: Sequence[str], home: str, scratch: Path, relay: bool,
           sandbox_exec: str) -> MacJail:
    roots = {"/run": scratch / "run", "/tmp": scratch / "tmp", home: scratch / "home"}
    for d in roots.values():
        d.mkdir(mode=0o700)
    readable: list[str] = []
    writable: list[str] = [str(scratch)]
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
            sockets.append(real)
        (writable if write else readable).append(real)

    groups = list(layout.mounts)
    i = 0
    while i < len(groups):
        g = tuple(str(x) for x in groups[i])
        op = g[0]
        if op in ("--bind", "--ro-bind") and len(g) == 3:
            if g[1] == "/dev/null" and op == "--ro-bind":
                # A program covered by an empty device: it is not there for the jail.
                denied.append(g[2])
                no_exec.append(os.path.realpath(g[2]))
            else:
                if op == "--ro-bind" and any(_under(os.path.realpath(g[1]), w)
                                             for w in writable[1:]):
                    # Bound again read-only inside a writable bind: sealed.
                    sealed.append(os.path.realpath(g[1]))
                bind(g[1], g[2], op == "--bind")
        elif op == "--tmpfs" and len(g) == 2:
            nxt = tuple(str(x) for x in groups[i + 1]) if i + 1 < len(groups) else ()
            if nxt == ("--remount-ro", g[1]):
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
            os.symlink(target, at)
        if layout.forward is not None and net and relay:
            run_relay = LoopbackRelay(layout.forward.socket, port=layout.forward.port)
        if run_relay is not None and run_relay.port != layout.forward.port:
            for host in ("127.0.0.1", "localhost"):
                aliases[f"{host}:{layout.forward.port}"] = f"{host}:{run_relay.port}"
        ordered = sorted(aliases.items(), key=lambda kv: -len(kv[0]))
        chdir = _rewrite(str(layout.chdir), ordered)
        if not any(_under(os.path.realpath(chdir), p) for p in [*readable, *writable]):
            raise Unsupported(f"its working directory {layout.chdir} is not one it may use")
        try:
            port = run_relay.port if run_relay is not None else (
                layout.forward.port if layout.forward is not None and net else 0)
            policy = macos_seatbelt.profile(
                writable, readable=readable, denied=denied, protected=sealed,
                sockets=list(dict.fromkeys(sockets)),
                net="app" if port else "none",
                app=(f"127.0.0.1:{port}",) if port else ())
        except ValueError as exc:
            raise Unsupported(f"its sandbox could not be written: {exc}") from exc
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
        return MacJail(argv=argv, policy=policy, scratch=scratch, aliases=ordered,
                       relay=run_relay,
                       setenv={k: _rewrite(v, ordered) for k, v in env.items()})
    except BaseException:
        if run_relay is not None:
            run_relay.close()
        raise
