# adapters/_shared/injail/preview_bridge.py
# Purpose: Standalone in-jail bridge (standard library only, run with the system Python and -I)
#   for an entry's live preview (manifest sandbox.preview): it lets Haskap reach the servers the
#   entry starts on loopback inside its jail (a dev server, a live-edit server), which nothing
#   outside the jail's network can otherwise reach. In DIR, a folder of the run's that is bound
#   into the jail, it keeps:
#   * bridge.sock: each connection's first line names a loopback port ("5173\n"); the bridge
#     joins the rest of the connection to 127.0.0.1:<port> (else [::1]:<port>) in the jail (a port in --exclude,
#     Haskap's own in the jail, or under 1024 is refused);
#   * ports.json: the loopback ports listening in the jail now ({"ports": [...], "at": ...}),
#     read from the jail's own /proc/net/tcp and tcp6 every second.
#   With --dial SOCKET (a jail on a machine, whose preview and exposed port Haskap's computer
#   reaches: the socket a tunnel home, harness.entries.inbound serve_machine_bridge), it also
#   keeps DIALS connections open to SOCKET, each waiting for a first line naming a port as
#   bridge.sock's do, then joined to that port, or "ports", then sent the ports listening now
#   as ports.json has them, a line ({"ports": [...]}) every second; a new one opened in its
#   place.
#   Then it replaces itself with the command; the bridge goes on in a child of its own until the
#   command's process is gone.
#   On Windows (harness.runtime.windows_jail: an AppContainer, whose loopback only its own
#   processes reach) the listening ports are read from Windows' TCP table, those of the jail's
#   own processes alone; an AppContainer may not read that table, so in a jail ports.json is
#   written by its launcher (harness.runtime.windows_launch, with this file's write_ports),
#   which may. Its Unix socket is made through winsock_unix (the file --unix-module names:
#   Windows' Python has no socket.AF_UNIX); the bridge, which holds the command's environment
#   and the run's grant in it, first closes itself to the jail's other programs (the file
#   --confine-module names, confine.py's protect_process); and the command runs as its child,
#   the bridge serving in this process until the command ends, with its exit code.
# Used by: harness.entries.broker (an entry or pack with sandbox.preview, here or on a machine),
#   read by harness.ui.previews (here) and harness.entries.inbound (on a machine).
#
#   python3 -I preview_bridge.py DIR [--exclude PORT ...] [--dial SOCKET]
#       [--unix-module WINSOCK_UNIX_PY] [--confine-module CONFINE_PY] -- COMMAND [ARGS...]

import json
import os
import socket
import sys
import threading
import time

LISTEN = "0A"
LOOPBACK4 = ("0100007F", "00000000")
LOOPBACK6 = ("00000000000000000000000001000000", "00000000000000000000000000000000")
WINDOWS = os.name == "nt"
# On Windows: set when the command has ended (the bridge then stops), the module that makes
# Unix sockets there (--unix-module), and the one that closes this process to the jail's other
# programs (--confine-module: adapters/_shared/injail/confine.py).
DONE = threading.Event()
UNIX = {}
CONFINE = {}
# On Windows: the command's process id, once started.
CHILD = {}


# Returns: Whether the command's process ``parent`` still runs (on Windows, the command this
#   process waits for).
def _alive(parent):
    if WINDOWS:
        return not DONE.is_set()
    return os.getppid() == parent


# Returns: A Unix socket connected to ``path``.
def _unix_connect(path):
    if WINDOWS:
        return UNIX["mod"].unix_connect(path, timeout=10)
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.connect(path)
    return conn


# Returns: The module of the Python file ``path`` (winsock_unix.py, or confine.py), loaded by
#   its path as module ``name``.
def _load(path, name="haskap_winsock_unix"):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _pipe(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


# Returns: A connection's first line (up to 8 bytes), stripped; None when it ends first.
def _first_line(conn):
    line = b""
    while not line.endswith(b"\n") and len(line) < 8:
        ch = conn.recv(1)
        if not ch:
            return None
        line += ch
    return line.strip()


def _port_of(line):
    try:
        return int(line)
    except (TypeError, ValueError):
        return None


# Returns: A connection to loopback port ``port`` in the jail: on 127.0.0.1, else on ::1 (a
#   server listening on "localhost" that resolved to IPv6 alone, as DuckDB's UI and Vite do).
def _upstream(port):
    try:
        up = socket.create_connection(("127.0.0.1", port), timeout=10)
    except OSError:
        up = socket.create_connection(("::1", port), timeout=10)
    up.settimeout(None)
    return up


# The connections kept open to a --dial socket at once, each waiting to be used (a browser
# opens several to a page at once).
DIALS = 8
# How often ports.json is written again while its ports stay the same (harness.ui.previews
# takes a list older than its FRESH_S for a run that is gone).
SAY_EVERY = 3.0


# Keeps one connection to the Unix socket ``path`` (a tunnel home) open and waiting, joined to
# the port its first line names when it comes (_serve), a new one opened in its place; while
# the command's process ``parent`` lives.
def _dial(path, exclude, parent):
    while _alive(parent):
        conn = None
        try:
            conn = _unix_connect(path)
            conn.settimeout(None)
            # (Waits for its first byte, then is the connection _serve takes.)
            first = conn.recv(1, socket.MSG_PEEK)
        except OSError:
            if conn is not None:
                conn.close()
            time.sleep(1.0)
            continue
        if not first:
            conn.close()
            time.sleep(1.0)
            continue
        threading.Thread(target=_serve, args=(conn, exclude, True), daemon=True).start()


# Sends connection ``conn`` (one home) the ports listening now, a line every second, until it
# closes.
def _list(conn, exclude):
    try:
        while True:
            conn.sendall((json.dumps({"ports": listening(exclude)}) + "\n").encode())
            time.sleep(1.0)
    except OSError:
        pass
    finally:
        conn.close()


def _serve(conn, exclude, home=False):
    try:
        line = _first_line(conn)
        if home and line == b"ports":
            return _list(conn, exclude)
        port = _port_of(line)
        if port is None or port < 1024 or port > 65535 or port in exclude:
            conn.close()
            return
        up = _upstream(port)
    except OSError:
        conn.close()
        return
    threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
    _pipe(up, conn)


def listening(exclude):
    if WINDOWS:
        return _windows_listening(exclude)
    found = set()
    for name, loop in (("/proc/net/tcp", LOOPBACK4), ("/proc/net/tcp6", LOOPBACK6)):
        try:
            with open(name) as f:
                rows = f.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            cols = row.split()
            if len(cols) < 4 or cols[3] != LISTEN:
                continue
            addr, _, port = cols[1].partition(":")
            p = int(port, 16)
            if addr in loop and p >= 1024 and p not in exclude:
                found.add(p)
    return sorted(found)


# Returns: The ids of the command's process and every process under it (a virtual environment's
#   python.exe starts its base interpreter as a child), from a snapshot of this PC's processes.
def _descendants(ctypes, wintypes, kernel32):
    class Entry(ctypes.Structure):
        _fields_ = (("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260))

    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    found = set(CHILD.values())
    if not found:
        return found
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return found
    parents = {}
    try:
        e = Entry()
        e.dwSize = ctypes.sizeof(Entry)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            parents[e.th32ProcessID] = e.th32ParentProcessID
            ok = kernel32.Process32NextW(snap, ctypes.byref(e))
    finally:
        kernel32.CloseHandle(snap)
    grew = True
    while grew:
        more = {p for p, up in parents.items() if up in found and p not in found}
        found |= more
        grew = bool(more)
    return found


# Returns: The ids of the processes in this process's own job (the jail's), with the command's
#   and every process under it.
def _our_processes():
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                   ctypes.c_void_p, wintypes.DWORD,
                                                   ctypes.POINTER(wintypes.DWORD)]
    room = 4096
    # JOBOBJECT_BASIC_PROCESS_ID_LIST: two counts, then each id (a ULONG_PTR).
    buf = ctypes.create_string_buffer(8 + room * ctypes.sizeof(ctypes.c_size_t))
    ours = _descendants(ctypes, wintypes, kernel32)
    # (No job handle: the job of this process, JobObjectBasicProcessIdList.)
    if kernel32.QueryInformationJobObject(None, 3, buf, len(buf), None):
        listed = int.from_bytes(buf.raw[4:8], "little")
        step = ctypes.sizeof(ctypes.c_size_t)
        for i in range(min(listed, room)):
            ours.add(int.from_bytes(buf.raw[8 + i * step:8 + (i + 1) * step], "little"))
    return ours


# Returns: The loopback (or every-address) TCP ports at or above 1024, not in ``exclude``,
#   listened on by a process of ``ours`` (default the jail's own job's and the command's:
#   Windows lists every program's), from Windows' table of listeners (IPv4 and IPv6); None when
#   Windows refuses this process the table (in an AppContainer).
def _windows_listening(exclude, ours=None):
    import ctypes
    from ctypes import wintypes

    iphlpapi = ctypes.WinDLL("iphlpapi")
    ours = _our_processes() if ours is None else ours
    found = set()
    # (Family, a row's size, where its local address, port and owner are, its loopback forms.)
    for family, size, addr_at, addr_len, port_at, pid_at, loops in (
            (2, 24, 4, 4, 8, 20, (bytes([127, 0, 0, 1]), bytes(4))),
            (23, 56, 0, 16, 20, 52, (bytes(15) + b"\x01", bytes(16)))):
        need = wintypes.DWORD(0)
        table = None
        for _ in range(4):
            table = ctypes.create_string_buffer(max(need.value, 4))
            # TCP_TABLE_OWNER_PID_LISTENER: each listener and the process that owns it.
            got = iphlpapi.GetExtendedTcpTable(table, ctypes.byref(need), False, family, 3, 0)
            if got == 0:
                break
            if got == 5:  # ERROR_ACCESS_DENIED
                return None
            if got != 122:  # ERROR_INSUFFICIENT_BUFFER
                table = None
                break
        if table is None:
            continue
        raw = table.raw
        count = int.from_bytes(raw[0:4], "little")
        for i in range(count):
            row = raw[4 + i * size:4 + (i + 1) * size]
            if len(row) < size:
                break
            port = int.from_bytes(row[port_at:port_at + 2], "big")
            pid = int.from_bytes(row[pid_at:pid_at + 4], "little")
            if (row[addr_at:addr_at + addr_len] in loops and port >= 1024
                    and port not in exclude and pid in ours):
                found.add(port)
    return sorted(found)


def _watch(where, exclude, parent):
    write_ports(where, lambda: listening(exclude), lambda: _alive(parent))


# Writes ports.json in folder ``where`` every second while ``alive()``: the ports ``ports()``
# gives (said again every few seconds while the same); stops when it gives None (this process
# may not read them: in a Windows jail its launcher writes them).
def write_ports(where, ports, alive):
    path = os.path.join(where, "ports.json")
    last, said = None, 0.0
    while alive():
        ports_now = ports()
        if ports_now is None:
            return
        ports_now = sorted(ports_now)
        # (Said again every few seconds while the same, so its "at" says the bridge lives.)
        if ports_now != last or time.monotonic() - said >= SAY_EVERY:
            tmp = path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"ports": ports_now, "at": time.time()}, f)
            os.replace(tmp, path)
            last, said = ports_now, time.monotonic()
        time.sleep(1.0)


def bridge(where, exclude, parent, dial=None):
    for _ in range(DIALS if dial else 0):
        threading.Thread(target=_dial, args=(dial, exclude, parent), daemon=True).start()
    # Bound by its name in the folder (a run's folder can be longer than a socket's address).
    if WINDOWS:
        # (Bound at its full path: winsock_unix names a long one through a short junction.)
        place = os.path.join(where, "bridge.sock")
        try:
            os.unlink(place)
        except OSError:
            pass
        srv = UNIX["mod"].unix_listen(place, 32)
    else:
        os.chdir(where)
        try:
            os.unlink("bridge.sock")
        except OSError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind("bridge.sock")
        os.chmod("bridge.sock", 0o600)
        srv.listen(32)
    threading.Thread(target=_watch, args=(where, exclude, parent), daemon=True).start()
    srv.settimeout(1.0)
    while _alive(parent):
        try:
            conn, _ = srv.accept()
        except TimeoutError:
            continue
        except OSError:
            break
        conn.settimeout(None)
        threading.Thread(target=_serve, args=(conn, exclude), daemon=True).start()


def main(argv):
    if "--" not in argv or len(argv) < 3:
        sys.stderr.write("usage: preview_bridge.py DIR [--exclude PORT ...] -- COMMAND\n")
        return 2
    cut = argv.index("--")
    head, command = argv[:cut], argv[cut + 1:]
    where, exclude, dial = head[0], set(), None
    i = 1
    while i < len(head):
        if head[i] == "--exclude" and i + 1 < len(head):
            exclude.add(int(head[i + 1]))
            i += 2
        elif head[i] == "--dial" and i + 1 < len(head):
            dial = head[i + 1]
            i += 2
        elif head[i] == "--unix-module" and i + 1 < len(head):
            UNIX["mod"] = _load(head[i + 1])
            i += 2
        elif head[i] == "--confine-module" and i + 1 < len(head):
            CONFINE["mod"] = _load(head[i + 1], "haskap_confine")
            i += 2
        else:
            i += 1
    parent = os.getpid()
    if WINDOWS:
        # No fork: the bridge serves on threads of this process while the command runs as its
        # child, and ends with it.
        import subprocess

        if "mod" not in UNIX or "mod" not in CONFINE:
            sys.stderr.write("preview_bridge.py: --unix-module and --confine-module are needed "
                             "on Windows\n")
            return 2
        # It starts the command with the jail's environment, the run's grant in it, so it is
        # closed to the jail's other programs first; they may still watch it (a command run by
        # BusyBox's sh, which asks about its parent before it waits at an exec).
        if not CONFINE["mod"].protect_process(observable=True):
            sys.stderr.write("preview_bridge.py: Windows did not close this process to the "
                             "jail's other programs; the command is not started\n")
            return 2
        threading.Thread(target=bridge, args=(where, exclude, parent, dial),
                         daemon=True).start()
        try:
            with subprocess.Popen(command) as proc:
                CHILD["pid"] = proc.pid
                return proc.wait()
        finally:
            DONE.set()
    if os.fork() == 0:
        # The command's output is its own: the bridge holds none of it open.
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        try:
            bridge(where, exclude, parent, dial)
        finally:
            os._exit(0)
    os.execvp(command[0], command)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
