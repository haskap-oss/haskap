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
# Used by: harness.entries.broker (an entry or pack with sandbox.preview, here or on a machine),
#   read by harness.ui.previews (here) and harness.entries.inbound (on a machine).
#
#   python3 -I preview_bridge.py DIR [--exclude PORT ...] [--dial SOCKET] -- COMMAND [ARGS...]

import json
import os
import socket
import sys
import threading
import time

LISTEN = "0A"
LOOPBACK4 = ("0100007F", "00000000")
LOOPBACK6 = ("00000000000000000000000001000000", "00000000000000000000000000000000")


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
    while os.getppid() == parent:
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            conn.connect(path)
            # (Waits for its first byte, then is the connection _serve takes.)
            first = conn.recv(1, socket.MSG_PEEK)
        except OSError:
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


def _watch(where, exclude, parent):
    path = os.path.join(where, "ports.json")
    last, said = None, 0.0
    while os.getppid() == parent:
        ports = listening(exclude)
        # (Said again every few seconds while the same, so its "at" says the bridge lives.)
        if ports != last or time.monotonic() - said >= SAY_EVERY:
            tmp = path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"ports": ports, "at": time.time()}, f)
            os.replace(tmp, path)
            last, said = ports, time.monotonic()
        time.sleep(1.0)


def bridge(where, exclude, parent, dial=None):
    for _ in range(DIALS if dial else 0):
        threading.Thread(target=_dial, args=(dial, exclude, parent), daemon=True).start()
    # Bound by its name in the folder (a run's folder can be longer than a socket's address).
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
    while os.getppid() == parent:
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
        else:
            i += 1
    parent = os.getpid()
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
