# adapters/_shared/injail/way_out_relay.py
# Purpose: Run as the first program of a container an entry starts on Haskap's container daemon
#   (harness.runtime.podman_engine), before the container's own command: it listens on the
#   container's loopback at the address the entry's programs reach Haskap's proxy at in its jail
#   (127.0.0.1:<port>, the run's in-jail forwarder there) and joins each connection to the
#   daemon's way out (169.254.1.3:3128, the run's single way out: model requests to the proxy,
#   CONNECT to the hosts it allows), so a wrapped agent in the container reaches its model and
#   the web exactly as it does in the jail, with nothing else changed. Then it becomes the
#   container's own command (exec), the relay running on beside it in a process of its own.
#   Where the port is already served (a container on --network host, in the daemon's own
#   network namespace, which serves the way out on it), it only becomes the command.
#   Standard library only.
# Used by: adapters/ai_scientist_v3_adapter/shim/haskap_docker.py (its agent containers' entrypoint),
#   tests/entries/test_ai_scientist_containers.py.
#
#   python3 -I way_out_relay.py PORT HOST HOST_PORT -- COMMAND...

from __future__ import annotations

import os
import socket
import sys
import threading


def _pipe(a: socket.socket, b: socket.socket) -> None:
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


def _serve(srv: socket.socket, host: str, port: int) -> None:
    while True:
        try:
            c, _ = srv.accept()
        except OSError:
            return
        try:
            up = socket.create_connection((host, port), timeout=30)
            up.settimeout(None)
        except OSError:
            c.close()
            continue
        threading.Thread(target=_pipe, args=(c, up), daemon=True).start()
        threading.Thread(target=_pipe, args=(up, c), daemon=True).start()


def main(argv: list[str]) -> int:
    if len(argv) < 5 or argv[3] != "--":
        print("usage: way_out_relay.py PORT HOST HOST_PORT -- COMMAND...", file=sys.stderr)
        return 64
    port, host, host_port, command = int(argv[0]), argv[1], int(argv[2]), argv[4:]
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("127.0.0.1", port))
    except OSError:
        # Already served there: a container on --network host shares the daemon's network
        # namespace, where the way out is served on this port too (podman_engine also_ports).
        srv.close()
        os.execvp(command[0], command)
    srv.listen(64)
    if os.fork() == 0:
        # The relay, in a process of its own for the container's life.
        os.setsid()
        _serve(srv, host, host_port)
        os._exit(0)
    srv.close()
    os.execvp(command[0], command)
    return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
