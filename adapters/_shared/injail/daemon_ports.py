# adapters/_shared/injail/daemon_ports.py
# Purpose: Standalone in-jail forwarder (standard library only, run with the system Python and
#   -I) for a run with Haskap's container daemon (harness.runtime.podman_engine): a container's
#   port the daemon publishes on 127.0.0.1 (kind's API server, written in the kubeconfig as
#   https://127.0.0.1:PORT) is on the loopback of the daemon's network namespace, which is not
#   the jail's, so kubectl in the jail reaches nothing there. For each port published on
#   127.0.0.1 (or every address) by a running container with one of the labels named (kind's
#   nodes: io.x-k8s.kind.cluster), asked of the daemon's Docker API ($DOCKER_HOST), this listens
#   on the jail's 127.0.0.1 at that same port and joins each connection to that port of the
#   daemon's loopback, through the Unix socket its sandbox serves them on
#   ($HASKAP_DAEMON_PORTS: "PORT\n", then the connection's bytes). The listeners go on in a
#   process of their own (its own session, no terminal) until the jail ends; a port already
#   listened on in the jail (a forwarder of an earlier call) is left as it is. Nothing is said;
#   the status is 0 when it found the daemon, else 1.
# Used by: adapters/_shared/injail/docker_user.sh (run as `kind`, after `kind create cluster`
#   and `kind export|get kubeconfig`), tests/entries/test_docker_user.py.
#
#   python3 -I daemon_ports.py [--label LABEL]...

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import urllib.parse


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


# Returns: The daemon's answer to GET ``path`` on Docker API socket ``sock``, as JSON.
def _get(sock: str, path: str):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(30)
    try:
        s.connect(sock)
        s.sendall(f"GET {path} HTTP/1.0\r\nHost: docker\r\n\r\n".encode())
        data = b""
        while (got := s.recv(65536)):
            data += got
    finally:
        s.close()
    head, _, body = data.partition(b"\r\n\r\n")
    if b" 200 " not in head.split(b"\r\n", 1)[0] + b" ":
        raise OSError(head.split(b"\r\n", 1)[0].decode(errors="replace"))
    return json.loads(body or b"[]")


# Returns: The ports the running containers with any of ``labels`` publish on 127.0.0.1 or every
#   address, from Docker API socket ``sock``.
def published(sock: str, labels) -> list[int]:
    ports: list[int] = []
    for label in labels:
        q = urllib.parse.quote(json.dumps({"label": [label]}))
        for c in _get(sock, f"/containers/json?filters={q}"):
            for p in c.get("Ports") or ():
                if (p.get("Type", "tcp") == "tcp" and p.get("PublicPort")
                        and p.get("IP", "") in ("", "0.0.0.0", "127.0.0.1", "::")):
                    ports.append(int(p["PublicPort"]))
    return list(dict.fromkeys(ports))


# Returns: A listener on the jail's 127.0.0.1 at ``port``, or None when it is taken.
def listen(port: int):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("127.0.0.1", port))
    except OSError:
        srv.close()
        return None
    srv.listen(128)
    return srv


# Serves listener ``srv`` (on ``port``): each connection joined to that port of the daemon's
# loopback through Unix socket ``ports``.
def serve(srv: socket.socket, port: int, ports: str) -> None:
    while True:
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            up.connect(ports)
            up.sendall(f"{port}\n".encode())
        except OSError:
            up.close()
            conn.close()
            continue
        threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
        threading.Thread(target=_pipe, args=(up, conn), daemon=True).start()


def main(argv: list[str]) -> int:
    labels = [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--label"] or [
        "io.x-k8s.kind.cluster"]
    host = os.environ.get("DOCKER_HOST", "")
    ports = os.environ.get("HASKAP_DAEMON_PORTS", "")
    if not host.startswith("unix://") or not ports:
        return 1
    try:
        found = published(host[len("unix://"):], labels)
    except (OSError, ValueError):
        return 1
    listeners = [(srv, p) for p in found if (srv := listen(p)) is not None]
    if not listeners:
        return 0
    if os.fork() != 0:
        for srv, _ in listeners:
            srv.close()
        return 0
    os.setsid()
    if os.fork() != 0:
        os._exit(0)
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    for srv, p in listeners[1:]:
        threading.Thread(target=serve, args=(srv, p, ports), daemon=True).start()
    serve(*listeners[0], ports)
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
