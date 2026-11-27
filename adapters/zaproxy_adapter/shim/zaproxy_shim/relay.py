# adapters/zaproxy_adapter/shim/zaproxy_shim/relay.py
# Runs inside ZAP's container (its image's own Python 3, -I, standard library only), copied into
# its /tmp by the shim. Haskap's container engine gives each exec a network of its own and no
# stdin, so a server ZAP starts there (its daemon's API, Webswing's GUI) cannot be reached from
# the entry's jail by TCP. Two roles carry each connection to it instead, through the
# container's /tmp (one folder every exec of the container shares):
#   run PORT[,PORT...] -- COMMAND...: starts COMMAND (ZAP's daemon, or Webswing) and, beside it
#     in the same exec, listens on DIR/<port>.sock for each port once the server answers there
#     (DIR/<port>.up then says so), joining each connection to 127.0.0.1:<port> there; ends
#     with COMMAND's status.
#   conn PORT ID: one connection, in an exec of its own: joins DIR/<port>.sock, writes what the
#     server sends to its stdout (the exec's output stream, which the shim reads) in records of
#     one BLOCK each (MAGIC, the length, the bytes, then zeros: Haskap's container engine sends
#     an exec's output on only when it has a whole 32 KiB block of it), and sends the
#     server what the shim drops in DIR/c/<ID>/: each piece <n> followed by its marker <n>.ok
#     (the same archive, so the piece is whole), in order; <n>.end closes its sending side.
# Used by: adapters/zaproxy_adapter/shim/zaproxy_shim/__main__.py (its daemon and gui modes).

import os
import socket
import subprocess
import sys
import threading
import time

DIR = "/tmp/haskap-relay"
# One record of a connection's output: MAGIC, its length (4 bytes, big-endian), its bytes, and
# zeros to the end of the block.
BLOCK = 32768
MAGIC = b"HXR1"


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
        try:
            b.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _listen(port):
    path = f"{DIR}/{port}.sock"
    try:
        os.unlink(path)
    except OSError:
        pass
    # Only once the server answers on its port: then DIR/<port>.up says so, before which the
    # shim starts no exec of its own (another exec of the container while ZAP starts can stop
    # it from starting).
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=2).close()
            break
        except OSError:
            time.sleep(0.5)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(64)
    with open(f"{DIR}/{port}.up", "w"):
        pass
    while True:
        conn, _ = srv.accept()
        try:
            up = socket.create_connection(("127.0.0.1", port), timeout=10)
            up.settimeout(None)
        except OSError:
            conn.close()
            continue
        for a, b in ((conn, up), (up, conn)):
            threading.Thread(target=_pipe, args=(a, b), daemon=True).start()


def run(ports, command):
    os.makedirs(f"{DIR}/c", exist_ok=True)
    for p in ports:
        threading.Thread(target=_listen, args=(p,), daemon=True).start()
    return subprocess.call(command)


def conn(port, cid):
    path, box = f"{DIR}/{port}.sock", f"{DIR}/c/{cid}"
    os.makedirs(box, exist_ok=True)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    for _ in range(600):
        try:
            s.connect(path)
            break
        except OSError:
            time.sleep(0.1)
    else:
        return 1
    done = threading.Event()

    def out():
        try:
            while True:
                data = s.recv(BLOCK - 8)
                if not data:
                    break
                rec = MAGIC + len(data).to_bytes(4, "big") + data
                rec += bytes(BLOCK - len(rec))
                while rec:
                    rec = rec[os.write(1, rec):]
        except OSError:
            pass
        done.set()

    threading.Thread(target=out, daemon=True).start()
    n, wait = 0, 0.002
    while not done.is_set():
        mark = f"{box}/{n}"
        if os.path.exists(mark + ".ok"):
            with open(mark, "rb") as f:
                data = f.read()
            for x in (mark, mark + ".ok"):
                os.unlink(x)
            try:
                s.sendall(data)
            except OSError:
                break
            n, wait = n + 1, 0.002
        elif os.path.exists(mark + ".end"):
            os.unlink(mark + ".end")
            try:
                s.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            done.wait()
            break
        else:
            time.sleep(wait)
            wait = min(wait * 2, 0.04)
    try:
        for name in os.listdir(box):
            os.unlink(f"{box}/{name}")
        os.rmdir(box)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["run"] and "--" in sys.argv:
        i = sys.argv.index("--")
        sys.exit(run([int(p) for p in sys.argv[2].split(",")], sys.argv[i + 1:]))
    if sys.argv[1:2] == ["conn"] and len(sys.argv) == 4:
        sys.exit(conn(int(sys.argv[2]), sys.argv[3]))
    print("usage: relay.py run PORTS -- COMMAND... | conn PORT ID", file=sys.stderr)
    sys.exit(2)
