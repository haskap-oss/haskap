# adapters/_shared/injail/target_forward.py
# Purpose: Standalone in-jail forwarder (standard library only, run with the system Python and
#   -I) for an entry whose run names a confirmed target app on this computer's loopback (a
#   server the person runs here, such as GPT-SoVITS on 127.0.0.1:9880, or their own app for
#   promptfoo to test): inside the jail, 127.0.0.1 is the jail's own loopback, so a program that
#   connects to the target's address reaches nothing. This listens there, on the target's own
#   port, and carries each connection to the run's way out as a CONNECT to exactly that
#   host:port (harness.entries.way_out: the person's confirmed target, each connection
#   recorded), then pipes the two. Then it replaces itself with the command; the forwarder goes
#   on in a child of its own until the command's process is gone. On Windows (no fork, and no
#   exec that keeps the process) it listens on threads of this process and runs the command as
#   its child, ending with it with the command's exit code; and since a container shares this
#   computer's ports, the target's own is the target's: it listens instead on the port the jail
#   serves the target's on (HASKAP_LOOPBACK_PORTS, "PORT=SERVED,...": harness.runtime
#   .windows_jail), on 127.0.0.1 and on ::1 where the computer has IPv6, and the launch's
#   debugger carries each connection the jail's programs make to the target's own port there
#   (harness.runtime.windows_mail_calls).
# Used by: harness.entries.broker (a launch request's "target_forward").
#
#   python3 -I target_forward.py --way-out [HOST:]PORT --target HOST:PORT [--as PORT]...
#       -- COMMAND [ARGS...]
#   (--as: the target's own port, the jail listening on the one --target names.)

import os
import socket
import sys
import threading

# The longest the way out may take to answer a CONNECT (seconds).
CONNECT_TIMEOUT = 30


# Copies ``src`` to ``dst`` until ``src`` ends, then shuts both down.
def _pipe(src, dst):
    try:
        while True:
            chunk = src.recv(65536)
            if not chunk:
                break
            dst.sendall(chunk)
    except OSError:
        pass
    for s in (src, dst):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


# Returns: A connection to the target through the way out on loopback ``way_out``, its CONNECT
#   answered with 200 (anything the way out sent after its answer kept in front), or None.
def _through(way_out, host, port):
    try:
        up = socket.create_connection(("127.0.0.1", way_out), timeout=CONNECT_TIMEOUT)
        up.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = up.recv(4096)
            if not chunk or len(buf) > 65536:
                up.close()
                return None, b""
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        if b" 200 " not in head.split(b"\r\n", 1)[0] + b" ":
            up.close()
            return None, b""
        up.settimeout(None)
        return up, rest
    except OSError:
        return None, b""


# Joins the jail's connection ``conn`` to the target ``host``:``port`` through the way out,
#   closing it when the way out refuses.
def _serve(conn, way_out, host, port):
    up, rest = _through(way_out, host, port)
    if up is None:
        conn.close()
        return
    try:
        if rest:
            conn.sendall(rest)
    except OSError:
        conn.close()
        up.close()
        return
    threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
    _pipe(up, conn)


# Returns: {the target's own port: the port the jail serves it on} (HASKAP_LOOPBACK_PORTS, on
#   Windows), {} for none or a malformed one.
def _served():
    try:
        return {int(a): int(b) for a, _, b in (
            x.partition("=") for x in os.environ.get("HASKAP_LOOPBACK_PORTS", "").split(",") if x)}
    except ValueError:
        return {}


# Returns: A socket listening on the jail's loopback at ``port`` (IPv6 for "::1").
def _bound(host, port):
    family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    srv = socket.socket(family, socket.SOCK_STREAM)
    # (On Windows SO_REUSEADDR would let another socket take the same port: exclusive there.)
    srv.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR),
                   1)
    srv.bind(("::1" if family == socket.AF_INET6 else "127.0.0.1", port))
    srv.listen(64)
    return srv


# Returns: A socket listening on ``host`` (127.0.0.1 or ::1) at ``port``, or None when this
#   computer has no such address (no IPv6: WSAEADDRNOTAVAIL, WSAEAFNOSUPPORT).
# Errors: OSError when it cannot listen there otherwise (the port taken).
def _also(port, host):
    try:
        return _bound(host, port)
    except OSError as exc:
        if getattr(exc, "winerror", None) in (10047, 10049):
            return None
        raise


# Serves each connection ``srv`` accepts (to the target ``host``:``port``) on a thread of its own.
def _accept(srv, way_out, host, port):
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=_serve, args=(conn, way_out, host, port), daemon=True).start()


# Returns: The command's exit code (on Linux it replaces this process instead), 64 for a
#   malformed command line, 70 when a listener cannot be bound.
def main(argv):
    if "--" not in argv:
        print("usage: target_forward.py --way-out PORT --target HOST:PORT -- COMMAND",
              file=sys.stderr)
        return 64
    at = argv.index("--")
    opts, command = argv[:at], argv[at + 1:]
    way_out, targets, listen = 0, [], {}
    i = 0
    while i < len(opts):
        if opts[i] == "--way-out":
            way_out = int(opts[i + 1].rpartition(":")[2])
        elif opts[i] == "--target":
            host, _, port = opts[i + 1].rpartition(":")
            targets.append((host.strip("[]"), int(port)))
        elif opts[i] == "--as" and targets:
            # The target's own port, where the jail listens on another (the port named after
            # --target): on Windows a container shares this computer's ports, so the target's
            # own is taken by the target itself, and the jail's programs are given the other.
            listen[len(targets) - 1] = targets[-1][1]
            targets[-1] = (targets[-1][0], int(opts[i + 1]))
        i += 2
    if not way_out or not targets or not command:
        return 64
    # (Each listener's port: the target's own, or the one named for it.)
    ports = [listen.get(k, p) for k, (_h, p) in enumerate(targets)]
    if sys.platform == "win32":
        # (A target the jail serves on another port: listened for there.)
        served = _served()
        moved = {k for k, (_h, p) in enumerate(targets) if k not in listen and p in served}
        ports = [served[p] if k in moved else at
                 for k, ((_h, p), at) in enumerate(zip(targets, ports))]
        return _run_beside(command, way_out, targets, ports, moved)
    parent = os.getpid()
    # Every listener bound before the command starts, so it finds them at once; one that
    # cannot be bound (its port taken in the jail) stops the run, saying which.
    ready_r, ready_w = os.pipe()
    if os.fork() == 0:
        import time

        os.close(ready_r)
        try:
            bound = [(_bound(h, at), h, p) for (h, p), at in zip(targets, ports)]
        except OSError as exc:
            os.write(ready_w, f"0{exc}".encode()[:500])
            os._exit(1)
        for srv, host, port in bound:
            threading.Thread(target=_accept, args=(srv, way_out, host, port),
                             daemon=True).start()
        os.write(ready_w, b"1")
        os.close(ready_w)
        while os.getppid() == parent:
            time.sleep(1.0)
        os._exit(0)
    os.close(ready_w)
    got = os.read(ready_r, 512)
    os.close(ready_r)
    if got[:1] != b"1":
        print(f"Haskap could not listen for the target app here: {got[1:].decode()}",
              file=sys.stderr)
        return 70
    os.execvp(command[0], command)


# Returns: The exit code of ``command``, run as this process's child once every listener of
#   ``targets`` is bound (each on its port of ``ports``, served on threads of this process
#   meanwhile; one the jail serves on a port of its own, its index in ``moved``, on that port of
#   the other of 127.0.0.1 and ::1 too, where this computer has IPv6, as the launch's debugger
#   carries a connection to either there); 70 when one cannot be.
def _run_beside(command, way_out, targets, ports, moved=()):
    import subprocess

    try:
        bound = [(_bound(h, at), h, p) for (h, p), at in zip(targets, ports)]
        for k, ((h, p), at) in enumerate(zip(targets, ports)):
            if k in moved and h in ("127.0.0.1", "localhost", "::1"):
                other = _also(at, "127.0.0.1" if h == "::1" else "::1")
                if other is not None:
                    bound.append((other, h, p))
    except OSError as exc:
        print(f"Haskap could not listen for the target app here: {exc}", file=sys.stderr)
        return 70
    for srv, host, port in bound:
        threading.Thread(target=_accept, args=(srv, way_out, host, port), daemon=True).start()
    with subprocess.Popen(command) as proc:
        try:
            return proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            return proc.wait()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
