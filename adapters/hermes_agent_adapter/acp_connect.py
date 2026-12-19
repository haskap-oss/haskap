# adapters/hermes_agent_adapter/acp_connect.py
# Purpose: The ACP agent command a person's editor (Zed, VS Code, JetBrains: any ACP client)
#   starts on this computer to reach Hermes Agent's ACP server in its sandbox, through the
#   preview of a running acp run (harness.ui.previews: its address with its one-time part, which
#   the acp page shows). It takes the preview's cookie from that address, asks the run's ACP
#   listener (adapters/hermes_agent_adapter/surfaces.py) for an `Upgrade: hermes-acp`
#   connection, and joins it to its own stdin and stdout, one JSON-RPC message a line, as an
#   ACP agent speaks: the editor's project folder is given as the run's working copy, and the
#   working copy's path in what Hermes answers is given back as the editor's folder, so its
#   tool calls and locations name the editor's files. Nothing else is read or sent.
#
#   python3 -I acp_connect.py 'http://localhost:<port>/?__haskap_preview=<token>'
#
# Used by: the person's editor (the acp run's page says how), tests/entries/
#   test_hermes_agent_adapter.py. Standard library only.

from __future__ import annotations

import json
import select
import socket
import sys
import threading
from urllib.parse import urlsplit

WINDOWS = sys.platform == "win32"
UPGRADE = "hermes-acp"
# How long it passes on what Hermes answers after the editor closed its input.
GRACE_S = 2.0
CWD_METHODS = ("session/new", "session/load", "session/resume", "session/list", "session/fork")


def _head(sock: socket.socket) -> tuple[str, dict, bytes]:
    buf = b""
    while b"\r\n\r\n" not in buf:
        got = sock.recv(4096)
        if not got:
            raise OSError("the run's preview closed the connection")
        buf += got
    head, _, rest = buf.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    headers: dict[str, list[str]] = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers.setdefault(k.strip().lower(), []).append(v.strip())
    return lines[0], headers, rest


# Returns: (the connection joined to the run's ACP listener, the bytes it sent past its
#   answer, the run's working copy as its jail names it).
# Errors: OSError saying why when the preview refuses it or is closed.
def connect(url: str) -> tuple[socket.socket, bytes, str]:
    u = urlsplit(url)
    host, port = u.hostname or "localhost", u.port or 80
    if host not in ("localhost", "127.0.0.1"):
        raise OSError("give the preview's address on this computer (http://localhost:<port>/...)")
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    target = (u.path or "/") + (f"?{u.query}" if u.query else "")
    s.sendall(f"GET {target} HTTP/1.1\r\nHost: localhost:{port}\r\nConnection: close\r\n\r\n"
              .encode())
    status, headers, _ = _head(s)
    s.close()
    cookie = next((c.split(";", 1)[0] for c in headers.get("set-cookie", [])
                   if c.startswith("haskap_preview_")), "")
    if not cookie:
        raise OSError(f"the preview did not let this connector in ({status}): open the acp run's "
                      "preview in Haskap and copy its address again")
    s = socket.create_connection(("127.0.0.1", port), timeout=30)
    s.sendall(f"GET /acp HTTP/1.1\r\nHost: localhost:{port}\r\nCookie: {cookie}\r\n"
              f"Upgrade: {UPGRADE}\r\nConnection: Upgrade\r\n\r\n".encode())
    status, headers, rest = _head(s)
    if " 101 " not in f"{status} ":
        raise OSError(f"the run's ACP listener refused the connection ({status})")
    s.settimeout(None)
    return s, rest, (headers.get("x-hermes-workspace") or [""])[0]


# Returns: ``path`` without the separator it ends with, and as the platform compares one: on
#   Windows "/" and "\\" are one, and so are a letter's two cases.
def _as_compared(path: str) -> str:
    path = path.rstrip("/\\") if WINDOWS else path.rstrip("/")
    return path.replace("\\", "/").lower() if WINDOWS else path


# Returns: ``value`` with every string naming the folder ``old`` or something in it given
#   ``new`` in its place.
def remap(value, old: str, new: str):
    if not old or not new or old == new:
        return value
    if isinstance(value, str):
        start = _as_compared(old)
        if _as_compared(value) == start or (_as_compared(value) + "/").startswith(start + "/"):
            return new.rstrip("/\\" if WINDOWS else "/") + value[len(start):]
        return value
    if isinstance(value, list):
        return [remap(v, old, new) for v in value]
    if isinstance(value, dict):
        return {k: remap(v, old, new) for k, v in value.items()}
    return value


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: acp_connect.py <the acp run's preview address>", file=sys.stderr)
        return 2
    try:
        sock, rest, workspace = connect(argv[0])
    except OSError as exc:
        print(f"Hermes Agent (Haskap): {exc}", file=sys.stderr)
        return 1
    editor = {"cwd": ""}
    out = sys.stdout.buffer

    def from_editor():
        try:
            for line in sys.stdin.buffer:
                try:
                    msg = json.loads(line)
                except ValueError:
                    sock.sendall(line)
                    continue
                if isinstance(msg, dict) and msg.get("method") in CWD_METHODS \
                        and isinstance(msg.get("params"), dict) \
                        and isinstance(msg["params"].get("cwd"), str):
                    editor["cwd"] = msg["params"]["cwd"]
                msg = remap(msg, editor["cwd"], workspace)
                sock.sendall((json.dumps(msg, ensure_ascii=False) + "\n").encode())
        except OSError:
            pass
        finally:
            # The editor is done: what Hermes still answers is passed on for a moment (the
            # preview ends a connection when either side closes it, so it is never half-closed).
            done.set()

    done = threading.Event()
    threading.Thread(target=from_editor, daemon=True).start()
    buf = rest
    try:
        while True:
            while b"\n" in buf:
                line, _, buf = buf.partition(b"\n")
                try:
                    msg = remap(json.loads(line), workspace, editor["cwd"])
                    line = json.dumps(msg, ensure_ascii=False).encode()
                except ValueError:
                    pass
                out.write(line + b"\n")
                out.flush()
            if not select.select([sock], [], [], GRACE_S)[0]:
                # (Nothing for a moment: done once the editor is.)
                if done.is_set():
                    break
                continue
            got = sock.recv(65536)
            if not got:
                break
            buf += got
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
