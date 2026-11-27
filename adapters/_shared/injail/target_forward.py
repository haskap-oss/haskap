# adapters/_shared/injail/target_forward.py
# Purpose: Standalone in-jail forwarder (standard library only, run with the system Python and
#   -I) for an entry whose run names a confirmed target app on this computer's loopback (a
#   server the person runs here, such as GPT-SoVITS on 127.0.0.1:9880, or their own app for
#   promptfoo to test): inside the jail, 127.0.0.1 is the jail's own loopback, so a program that
#   connects to the target's address reaches nothing. This listens there, on the target's own
#   port, and carries each connection to the run's way out as a CONNECT to exactly that
#   host:port (harness.entries.way_out: the person's confirmed target, each connection
#   recorded), then pipes the two. Then it replaces itself with the command; the forwarder goes
#   on in a child of its own until the command's process is gone.
# Used by: harness.entries.broker (a launch request's "target_forward").
#
#   python3 -I target_forward.py --way-out PORT --target HOST:PORT -- COMMAND [ARGS...]

import os
import socket
import sys
import threading

# The longest the way out may take to answer a CONNECT (seconds).
CONNECT_TIMEOUT = 30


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


# Returns: A socket listening on the jail's loopback at ``port`` (IPv6 for "::1").
def _bound(host, port):
    family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    srv = socket.socket(family, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("::1" if family == socket.AF_INET6 else "127.0.0.1", port))
    srv.listen(64)
    return srv


def _accept(srv, way_out, host, port):
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=_serve, args=(conn, way_out, host, port), daemon=True).start()


def main(argv):
    if "--" not in argv:
        print("usage: target_forward.py --way-out PORT --target HOST:PORT -- COMMAND",
              file=sys.stderr)
        return 64
    at = argv.index("--")
    opts, command = argv[:at], argv[at + 1:]
    way_out, targets = 0, []
    i = 0
    while i < len(opts):
        if opts[i] == "--way-out":
            way_out = int(opts[i + 1])
        elif opts[i] == "--target":
            host, _, port = opts[i + 1].rpartition(":")
            targets.append((host.strip("[]"), int(port)))
        i += 2
    if not way_out or not targets or not command:
        return 64
    parent = os.getpid()
    # Every listener bound before the command starts, so it finds them at once; one that
    # cannot be bound (its port taken in the jail) stops the run, saying which.
    ready_r, ready_w = os.pipe()
    if os.fork() == 0:
        import time

        os.close(ready_r)
        try:
            bound = [(_bound(h, p), h, p) for h, p in targets]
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


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
