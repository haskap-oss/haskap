# harness/entries/inbound.py
# Purpose: The servers an entry runs for the person's own services to call into (manifest
#   network.inbound: Hermes Agent's webhook platforms, BlueBubbles posting each iMessage to its
#   webhook, LINE, Teams and WhatsApp Cloud to theirs). Inside its jail its server listens on
#   the jail's own loopback, which nothing outside can reach; here Haskap listens for it on
#   this computer, at the port its connected account names (the default upstream gives when
#   it names none), on loopback or at the address the account's host variable names (as
#   upstream binds it there), and carries each connection to that port in the jail through the
#   in-jail bridge (adapters/_shared/injail/preview_bridge.py: its socket's first line names
#   the port). Each connection is recorded. On Windows, whose jail's loopback ports are this
#   PC's (so its server cannot listen at the port Haskap listens at for it), its server is given
#   a free port of its own on loopback by the account's variables (``inside``), which the bridge
#   carries each connection to. Also a port an entry point exposes to this
#   computer for one run (LaunchPlan.exposed_port: ZAP's proxy for the person's own browser),
#   listened for on loopback and carried in through its preview's bridge (exposed,
#   serve_exposed). For a jail on a machine, its preview's bridge here (serve_machine_bridge):
#   a stand-in for the bridge's socket and list of ports in the run's preview folder on this
#   computer, each connection to it joined to one of the connections the bridge there keeps
#   open home through a tunnel (dial_socket), so its live preview (harness.ui.previews) and its
#   exposed port reach it as they do a jail here.
# Used by: harness.entries.run (a run of an entry with network.inbound, an exposed port, or a
#   live preview on a machine), harness.entries.broker (the bridge in its jail).

from __future__ import annotations

import contextlib
import ipaddress
import socket
import sys
import threading
from pathlib import Path

from harness.runtime import file_lock

# The in-jail bridge's socket in its folder (preview_bridge.py's).
BRIDGE = "bridge.sock"
# The folder of the run's scratch the bridge keeps it in.
DIR = "inbound"


# Returns: The address to listen at for ``value`` (an account's host variable): an IP address
#   of this computer's as given (0.0.0.0 or :: for every one, as upstream binds there), else
#   (unset, "localhost", a name) this computer's loopback.
def _host(value: str) -> str:
    v = (value or "").strip().strip("[]")
    if not v or v.lower() == "localhost":
        return "127.0.0.1"
    try:
        return str(ipaddress.ip_address(v))
    except ValueError:
        return "127.0.0.1"


# Returns: [(address, port, account)] to listen at for manifest ``m``'s inbound servers whose
#   accounts are connected, a port once: those a run of entry point ``point`` has ("": any).
def listeners(m, point: str = "") -> list[tuple[str, int, str]]:
    wanted = getattr(getattr(m, "network", None), "inbound", ()) or ()
    if not wanted:
        return []
    from harness.entries import accounts

    env = accounts.env_for(m)
    out: list[tuple[str, int, str]] = []
    seen: set[int] = set()
    for i in wanted:
        if not accounts.connected(i.account) or (point and i.entry_points
                                                 and point not in i.entry_points):
            continue
        given = str(env.get(i.port_env) or "").strip()
        port = int(given) if given.isdigit() and 1024 <= int(given) <= 65535 else i.port
        if port in seen:
            continue
        seen.add(port)
        out.append((_host(str(env.get(i.host_env) or "")), port, i.account))
    return out


# Returns: What to tell the person, one sentence for each inbound server of ``m`` whose
#   account is connected, when it cannot be carried into the run's jail: on a Mac (the
#   sandbox lets a program bind no port of its own that this computer's services could
#   reach, and Haskap does not loosen it) or in a jail on a machine (``machine``). [] on
#   Linux and Windows on this computer, which carry them (listeners), or for an entry with
#   none.
def unavailable(m, platform: str, machine: bool = False, point: str = "") -> list[str]:
    if carried(platform) and not machine:
        return []
    where = "on a machine" if machine else "on a Mac"
    why = ("a jail on a machine carries no webhook in yet" if machine else
           "its sandbox lets a program listen on no port that a service of yours could "
           "reach, and Haskap does not loosen it for this")
    return [f"its {account} webhook is not carried in {where}: {why}; its server there "
            "receives nothing, so run it on Linux on this computer to receive "
            f"{account}'s calls"
            for _h, _p, account in listeners(m, point)]


# Returns: Whether a jail on this computer, on ``platform`` (a sys.platform), has its webhooks
#   carried in: on Linux (its own network) and Windows (its server on a port of its own,
#   ``inside``).
def carried(platform: str) -> bool:
    return platform.startswith("linux") or platform == "win32"


# Returns: (each port of ``listen`` (listeners) -> the port its server listens at in the jail,
#   the variables of manifest ``m``'s inbound servers that tell it so): on Windows, whose jail's
#   loopback ports are this PC's, a free port of this PC's for each, on loopback (where the
#   bridge reaches it, as a Linux jail's own network has only loopback), given by each
#   connected account's port and host variables; elsewhere each its own port, and none.
def inside(m, listen: list[tuple[str, int, str]],
           platform: str = sys.platform) -> tuple[dict[int, int], dict[str, str]]:
    if platform != "win32":
        return {port: port for _h, port, _a in listen}, {}
    from harness.entries import accounts
    from harness.platform.windows import windows_jail

    ports = {port: windows_jail.free_port() for _h, port, _a in listen}
    by_account = {account: port for _h, port, account in listen}
    given = accounts.env_for(m)
    env: dict[str, str] = {}
    for i in getattr(getattr(m, "network", None), "inbound", ()) or ():
        # (An account sharing another's port is the same listener: listeners lists it once.)
        port = by_account.get(i.account)
        if port is None:
            named = str(given.get(i.port_env) or "").strip()
            port = int(named) if named.isdigit() else i.port
            if port not in ports or not accounts.connected(i.account):
                continue
        env[i.port_env] = str(ports[port])
        env[i.host_env] = "127.0.0.1"
    return ports, env


# Copies what ``src`` sends to ``dst`` until it ends, then shuts both down.
def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            chunk = src.recv(65536)
            if not chunk:
                break
            dst.sendall(chunk)
    except OSError:
        pass
    for s in (src, dst):
        with contextlib.suppress(OSError):
            s.shutdown(socket.SHUT_RDWR)


# Connects Unix socket ``s`` to the bridge's socket at ``bridge``: through its folder's own
#   descriptor where there is one (/proc/self/fd/<n>/bridge.sock), since a run's folder can be
#   longer than a socket's address may be.
# Errors: OSError when it cannot be reached.
def _connect(s: socket.socket, bridge: Path) -> None:
    import os

    if not os.path.isdir("/proc/self/fd"):
        s.connect(str(bridge))
        return
    fd = os.open(bridge.parent, os.O_PATH | os.O_DIRECTORY | file_lock.BINARY)
    try:
        s.connect(f"/proc/self/fd/{fd}/{bridge.name}")
    finally:
        os.close(fd)


# Carries connection ``conn`` to ``port`` in the jail through the bridge at ``bridge``.
#   (On Windows, whose Python has no socket.AF_UNIX, through winsock_unix.)
def _carry(conn: socket.socket, bridge: Path, port: int) -> None:
    if sys.platform == "win32":
        from harness.runtime import winsock_unix

        try:
            up = winsock_unix.unix_connect(str(bridge), timeout=10)
        except OSError:
            conn.close()
            return
    else:
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        up.settimeout(10)
        if sys.platform != "win32":
            _connect(up, Path(bridge))
        up.sendall(f"{port}\n".encode())
        up.settimeout(None)
    except OSError:
        up.close()
        conn.close()
        return
    threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
    _pipe(up, conn)
    conn.close()
    up.close()


# Listens at each of ``listen`` ([(address, port, account)]) while the block runs, carrying
#   each connection to its port in the jail (``ports``: the port its server listens at there,
#   when not its own: ``inside``) through the bridge in ``folder``; ``emit`` is told of each
#   listener and each connection.
# Errors: OSError (with the address) when one cannot be listened at (another program has it).
@contextlib.contextmanager
def serve(listen: list[tuple[str, int, str]], folder: Path, emit,
          ports: dict[int, int] | None = None):
    servers: list[socket.socket] = []
    stop = threading.Event()
    bridge = Path(folder) / BRIDGE

    def accept(srv: socket.socket, port: int, account: str) -> None:
        while not stop.is_set():
            try:
                conn, peer = srv.accept()
            except OSError:
                return
            emit({"event": "adapter_control", "control": "inbound_connection",
                  "port": port, "account": account, "from": str(peer[0])})
            threading.Thread(target=_carry, args=(conn, bridge, (ports or {}).get(port, port)),
                             daemon=True).start()

    try:
        for host, port, account in listen:
            fam = socket.AF_INET6 if ":" in host else socket.AF_INET
            srv = socket.socket(fam, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                srv.bind((host, port))
            except OSError as exc:
                srv.close()
                raise OSError(f"cannot listen at {host}:{port} for its {account} webhook "
                              f"(another program has it?): {exc.strerror}") from exc
            srv.listen(16)
            servers.append(srv)
            emit({"event": "adapter_control", "control": "inbound", "host": host,
                  "port": port, "account": account,
                  "reason": f"its {account} webhook listens at {host}:{port} on this "
                            "computer, carried into its jail"})
            threading.Thread(target=accept, args=(srv, port, account), daemon=True).start()
        yield servers
    finally:
        stop.set()
        for srv in servers:
            with contextlib.suppress(OSError):
                srv.shutdown(socket.SHUT_RDWR)
            srv.close()


# Returns: A listening socket on this computer's loopback for a jail's port ``port`` its entry
#   point exposes to this computer for one run (LaunchPlan.exposed_port: ZAP's proxy for the
#   person's own browser): at the same port when it is free, else at one the kernel gives. On
#   Windows always at one the kernel gives: a jail's loopback ports are this PC's there, so its
#   own port is its program's to listen on.
def exposed(port: int) -> socket.socket:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        srv.bind(("127.0.0.1", 0 if sys.platform == "win32" else port))
    except OSError:
        srv.bind(("127.0.0.1", 0))
    srv.listen(64)
    return srv


# The file in a preview's folder naming the port it exposes to this computer while it is served
# (serve_exposed): {"host", "port", "inside", "what", "at"}, its "at" made new every SAID_EVERY
# seconds meanwhile, which the run's page shows (harness.ui.previews.exposed_of).
EXPOSED = "exposed.json"
SAID_EVERY = 3.0
# How long a connection here waits for one of the jail's on a machine (serve_machine_bridge).
DIAL_WAIT = 30.0
# The bridge's list of ports in its folder (preview_bridge.py's; harness.ui.previews reads it).
PORTS = "ports.json"
# How long the list of ports from a machine may be silent before it is asked again.
PORTS_SILENT = 10.0


# Returns: A Unix socket listening at ``path`` (a short one: a run's private folder) for the
#   connections the bridge in a jail on a machine opens home through its tunnel
#   (preview_bridge.py --dial), for serve_machine_bridge.
def dial_socket(path: Path) -> socket.socket:
    import os

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    os.chmod(path, 0o600)
    srv.listen(64)
    return srv


# Serves listening socket ``srv`` (exposed's) while the block runs, carrying each connection to
#   ``port`` in the jail through the bridge in ``folder`` (its preview's: for a jail on a
#   machine, ``machine``, serve_machine_bridge's there, which joins it to one of the
#   connections the bridge there keeps open home). ``emit`` is told of the listener and of
#   each connection (``what`` names what listens: "OWASP ZAP's proxy"), and its address is in
#   ``folder``/EXPOSED meanwhile. Closed when the block ends.
@contextlib.contextmanager
def serve_exposed(srv: socket.socket, port: int, folder: Path, emit, what: str,
                  machine: bool = False):
    import json
    import time

    stop = threading.Event()
    bridge = Path(folder) / BRIDGE
    host, at = srv.getsockname()[:2]
    said = Path(folder) / EXPOSED

    def say() -> None:
        while not stop.is_set():
            with contextlib.suppress(OSError):
                Path(folder).mkdir(parents=True, exist_ok=True)
                part = said.with_name(EXPOSED + ".part")
                part.write_text(json.dumps({"host": host, "port": at, "inside": port,
                                            "what": what, "at": time.time()}),
                                encoding="utf-8")
                file_lock.replace(part, said)
            stop.wait(SAID_EVERY)

    def accept() -> None:
        while not stop.is_set():
            try:
                conn, peer = srv.accept()
            except OSError:
                return
            emit({"event": "adapter_control", "control": "exposed_connection",
                  "port": at, "inside": port, "from": str(peer[0])})
            threading.Thread(target=_carry, args=(conn, bridge, port), daemon=True).start()

    emit({"event": "adapter_control", "control": "exposed_port", "host": host, "port": at,
          "inside": port,
          "reason": f"{what} listens at {host}:{at} on this computer for this run alone, "
                    "carried into its jail" + (" on the machine" if machine else "")})
    saying = threading.Thread(target=say, daemon=True)
    saying.start()
    threading.Thread(target=accept, daemon=True).start()
    try:
        yield srv
    finally:
        stop.set()
        saying.join(timeout=5)
        with contextlib.suppress(OSError):
            said.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            srv.shutdown(socket.SHUT_RDWR)
        srv.close()


# Serves, while the block runs, the bridge of a jail on a machine (preview_bridge.py --dial)
#   in ``folder`` here (the run's preview folder), as the bridge itself serves a jail here:
#   * BRIDGE (owner-only): each connection's first line names a port ("5173\n"), and the rest
#     of it is joined to one of the connections the bridge there keeps open home through its
#     tunnel to ``dial`` (dial_socket's), sent that line first, so the bridge there joins it to
#     that loopback port in its jail (refusing, as here, a port it excludes or under 1024);
#   * PORTS: the ports listening in that jail now ({"ports", "at"}), from one of those
#     connections asked for them ("ports\n", a line a second back), "at" this computer's time.
#   Both are taken away, and ``dial`` closed, when the block ends.
# Errors: OSError when BRIDGE cannot be listened at.
@contextlib.contextmanager
def serve_machine_bridge(dial: socket.socket, folder: Path):
    import json
    import os
    import queue
    import time

    from harness.runtime import sock_compat

    folder = Path(folder)
    stop = threading.Event()
    waiting: queue.Queue = queue.Queue()
    taken: set[socket.socket] = set()
    listed = folder / PORTS
    here = folder / BRIDGE
    try:
        folder.mkdir(parents=True, exist_ok=True)
        # (One left from an earlier run in the same folder is not this run's.)
        for old in (here, listed):
            if os.path.lexists(old):
                old.unlink()
        srv = sock_compat.listen_private(str(here), 64)
    except OSError:
        dial.close()
        raise

    def dialled() -> None:
        # The bridge's connections home, each kept until a connection here takes it.
        while not stop.is_set():
            try:
                c, _ = dial.accept()
            except OSError:
                return
            waiting.put(c)

    # Returns: One of the bridge's connections home still open, within ``wait`` seconds, or
    #   None.
    def take(wait: float) -> socket.socket | None:
        end = time.monotonic() + wait
        while not stop.is_set():
            try:
                c = waiting.get(timeout=max(0.1, min(1.0, end - time.monotonic())))
            except queue.Empty:
                if time.monotonic() >= end:
                    return None
                continue
            try:
                # (The bridge sends nothing first: anything here, or its end, is one the
                # machine closed meanwhile, passed over.)
                c.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
            except BlockingIOError:
                taken.add(c)
                return c
            except OSError:
                pass
            c.close()
        return None

    def say(ports: list[int]) -> None:
        part = listed.with_name(PORTS + ".part")
        part.write_text(json.dumps({"ports": ports, "at": time.time()}), encoding="utf-8")
        file_lock.replace(part, listed)

    def watch() -> None:
        # The ports listening there, said here as each line of them comes.
        while not stop.is_set():
            c = take(1.0)
            if c is None:
                continue
            try:
                c.sendall(b"ports\n")
                c.settimeout(1.0)
                buf, quiet = b"", 0.0
                while not stop.is_set() and quiet < PORTS_SILENT:
                    try:
                        got = c.recv(65536)
                    except TimeoutError:
                        quiet += 1.0
                        continue
                    if not got:
                        break
                    quiet = 0.0
                    buf += got
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        try:
                            doc = json.loads(line)
                        except ValueError:
                            continue
                        ports = doc.get("ports") if isinstance(doc, dict) else None
                        if isinstance(ports, list):
                            say(sorted({p for p in ports if isinstance(p, int)
                                        and not isinstance(p, bool) and 1024 <= p <= 65535}))
                    if len(buf) > 65536:
                        break
            except OSError:
                pass
            finally:
                taken.discard(c)
                c.close()

    # Returns: The port connection ``conn``'s first line names, or None.
    def port_of(conn: socket.socket) -> int | None:
        conn.settimeout(10)
        line = b""
        while not line.endswith(b"\n") and len(line) < 8:
            ch = conn.recv(1)
            if not ch:
                return None
            line += ch
        try:
            port = int(line.strip())
        except ValueError:
            return None
        return port if 1024 <= port <= 65535 else None

    def carry(conn: socket.socket) -> None:
        up = None
        try:
            port = port_of(conn)
            up = take(DIAL_WAIT) if port is not None else None
            if up is None:
                conn.close()
                return
            up.sendall(f"{port}\n".encode())
            conn.settimeout(None)
        except OSError:
            for c in (conn, *((up,) if up is not None else ())):
                c.close()
                taken.discard(c)
            return
        threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
        _pipe(up, conn)
        conn.close()
        up.close()
        taken.discard(up)

    def accept() -> None:
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=carry, args=(conn,), daemon=True).start()

    for job in (dialled, watch, accept):
        threading.Thread(target=job, daemon=True).start()
    try:
        yield here
    finally:
        stop.set()
        for s in (srv, dial):
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)
            s.close()
        for old in (here, listed):
            with contextlib.suppress(OSError):
                old.unlink(missing_ok=True)
        while not waiting.empty():
            with contextlib.suppress(OSError):
                waiting.get_nowait().close()
        for c in list(taken):
            with contextlib.suppress(OSError):
                c.shutdown(socket.SHUT_RDWR)
