# adapters/pr_agent_adapter/shim/haskap_way_out.py
# Purpose: An ssh ProxyCommand: takes ssh's connection to the person's Gerrit server through the run's
#   one way out (HTTPS_PROXY, a CONNECT to the server and port), which decides whether it may be
#   reached and records it. Standard library only.
# Used by: adapters/pr_agent_adapter/shim/haskap_pr_agent_hosts.py (ssh_setup):
#   python -I haskap_way_out.py HOST PORT

from __future__ import annotations

import os
import socket
import sys
import threading
from urllib.parse import urlsplit


# Copies what ``read`` gives to ``write`` until it ends, then calls ``end``.
def copy(read, write, end) -> None:
    try:
        while data := read(65536):
            write(data)
    except OSError:
        pass
    finally:
        end()


def main() -> int:
    host, port = sys.argv[1], int(sys.argv[2])
    way = urlsplit(os.environ.get("HTTPS_PROXY", ""))
    conn = socket.create_connection((way.hostname or "127.0.0.1", way.port or 80), timeout=60)
    conn.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
    head = b""
    while b"\r\n\r\n" not in head:
        got = conn.recv(1)
        if not got:
            break
        head += got
    if b" 200 " not in head.split(b"\r\n", 1)[0] + b" ":
        print(f"{host}:{port} cannot be reached from this run", file=sys.stderr)
        return 1
    conn.settimeout(None)

    # The end of what ssh sends, told to the server.
    def half() -> None:
        try:
            conn.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    threading.Thread(target=copy, daemon=True, args=(
        lambda n: os.read(0, n), conn.sendall, half)).start()
    copy(conn.recv, lambda data: os.write(1, data), conn.close)
    return 0


if __name__ == "__main__":
    sys.exit(main())
