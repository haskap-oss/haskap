#!/usr/bin/python3 -I
# adapters/_shared/injail/stack_mcp_bridge.py
# Purpose: The MCP server a host agent starts over stdio for its skill pack's service stack
#   (manifest sandbox.stack.mcp: Penpot's): it carries each JSON-RPC message the host writes
#   to the stack server's Streamable HTTP endpoint through Haskap's gate, a Unix socket bound
#   into the host's jail (harness.entries.stack_gate, which checks each call outside the jail
#   and adds the server's token), and writes each answer back, one JSON object per line. An
#   answer that comes as an event stream is written as each of its messages. Notifications
#   (no id) are answered by nothing.
# Used by: harness.entries.packs.mcp_servers (the host's MCP configuration). Standard library
#   only; imports nothing from Haskap.
#
#   HASKAP_STACK_MCP_SOCKET  the gate's socket in the host's jail
#   HASKAP_STACK_MCP_PATH    the server's endpoint ("/mcp")

from __future__ import annotations

import json
import os
import sys
import threading

# Haskap's sockets through socket.AF_UNIX, or Winsock's on Windows (unix_client.py).
try:
    from . import unix_client
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out
    import unix_client

SOCKET_ENV = "HASKAP_STACK_MCP_SOCKET"
PATH_ENV = "HASKAP_STACK_MCP_PATH"
# A tool may take this long (Penpot's own bound on a call is 120 s).
TIMEOUT_S = 600
_OUT = threading.Lock()
_HEADERS: dict[str, str] = {}


def _write(obj) -> None:
    with _OUT:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()


# Returns: (status, {lower-cased header: value}, body) of POSTing ``body`` to the gate.
def _post(sock: str, path: str, body: bytes) -> tuple[int, dict, bytes]:
    s = unix_client.connect(sock, TIMEOUT_S)
    head = [f"POST {path} HTTP/1.1", "Host: haskap", "Content-Type: application/json",
            "Accept: application/json, text/event-stream", f"Content-Length: {len(body)}",
            "Connection: close", *(f"{k}: {v}" for k, v in sorted(_HEADERS.items()))]
    with s:
        s.sendall(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body)
        data = b""
        while True:
            chunk = s.recv(1 << 16)
            if not chunk:
                break
            data += chunk
    top, _, rest = data.partition(b"\r\n\r\n")
    lines = top.decode("latin-1").split("\r\n")
    parts = lines[0].split()
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 502
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    if "chunked" in headers.get("transfer-encoding", "").lower():
        rest = _unchunk(rest)
    return status, headers, rest


def _unchunk(data: bytes) -> bytes:
    out = b""
    while data:
        size_line, _, data = data.partition(b"\r\n")
        try:
            size = int(size_line.split(b";")[0].strip() or b"0", 16)
        except ValueError:
            break
        if size == 0:
            break
        out += data[:size]
        data = data[size + 2:]
    return out


# Returns: The JSON-RPC messages in an answer: its JSON, or each message of its event stream.
def _messages(headers: dict, body: bytes) -> list:
    if "text/event-stream" in headers.get("content-type", ""):
        out, data = [], []
        for line in body.decode("utf-8", "replace").splitlines() + [""]:
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif not line.strip() and data:
                try:
                    out.append(json.loads("\n".join(data)))
                except ValueError:
                    pass
                data = []
        return out
    if not body.strip():
        return []
    try:
        got = json.loads(body)
    except ValueError:
        return []
    return got if isinstance(got, list) else [got]


def _one(sock: str, path: str, line: str) -> None:
    try:
        msg = json.loads(line)
    except ValueError:
        _write({"jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": "not JSON"}})
        return
    mid = msg.get("id") if isinstance(msg, dict) else None
    try:
        status, headers, body = _post(sock, path, line.encode("utf-8"))
    except OSError as exc:
        if mid is not None:
            _write({"jsonrpc": "2.0", "id": mid, "error": {
                "code": -32000, "message": f"the design server is not reachable ({exc})"}})
        return
    if isinstance(msg, dict) and msg.get("method") == "initialize":
        # The session's own headers, sent with every later request, as MCP asks.
        if headers.get("mcp-session-id"):
            _HEADERS["mcp-session-id"] = headers["mcp-session-id"]
        version = ((_messages(headers, body) or [{}])[0].get("result") or {}).get(
            "protocolVersion") if status < 300 else None
        if version:
            _HEADERS["mcp-protocol-version"] = str(version)
    got = _messages(headers, body)
    for m in got:
        _write(m)
    if not got and mid is not None:
        _write({"jsonrpc": "2.0", "id": mid, "error": {
            "code": -32000, "message": f"the design server answered {status}: "
                                       f"{body[:300].decode('utf-8', 'replace')}"}})


def main() -> int:
    sock = os.environ.get(SOCKET_ENV, "")
    path = os.environ.get(PATH_ENV, "") or "/mcp"
    if not sock:
        print("stack_mcp_bridge: not given the gate's socket", file=sys.stderr)
        return 2
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            first = json.loads(line).get("method") == "initialize"
        except (ValueError, AttributeError):
            first = False
        if first:
            # initialize first and alone: its answer sets the session's headers.
            _one(sock, path, line)
            continue
        # Each other message on its own, so a long tool call holds up nothing else; those
        # still running when the host closes stdin are finished first.
        threading.Thread(target=_one, args=(sock, path, line)).start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
