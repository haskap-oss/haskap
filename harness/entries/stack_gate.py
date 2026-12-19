# harness/entries/stack_gate.py
# Purpose: The gate between a host agent and the MCP server of its skill pack's service stack
#   (manifest sandbox.stack.mcp: Penpot's): a Unix socket, served outside the host's jail and
#   bound into it, that takes the Streamable HTTP requests of Haskap's bridge in the jail
#   (adapters/_shared/injail/stack_mcp_bridge.py) and carries each to the server's endpoint
#   in the stack through the stack's relay (harness.runtime.service_stack), after checking it:
#   * only POSTs of JSON-RPC to the server's one path pass (a GET, a DELETE or another path is
#     answered here, never carried);
#   * a tools/call names one of the tools the manifest lets its host call, else it is refused
#     here as a JSON-RPC error;
#   * a call of a tool that runs code (stack.mcp.code_tools: Penpot's execute_code, JavaScript
#     run by Penpot's plugin) is shown to Haskap's command check first, as the program it is
#     (`node --input-type=module <<'JS' ...`), and one the check does not allow never reaches
#     the server: its answer is the check's reason, as the tool's error;
#   * the token the stack's setup left in its state folder (a local account's token in a
#     local instance) is added by the gate as the query parameter the server reads, so the
#     host never holds it.
#   Being outside the host's jail, the gate cannot be gone around: a request the host's
#   programs make to its socket themselves is checked the same.
# Used by: harness.entries.broker (one gate per launch of such a pack), on a machine
#   harness.entries.remote_agent (the gate runs there, beside the stack),
#   tests/entries/test_service_stack.py.

from __future__ import annotations

import contextlib
import json
import os
import socket
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote

from adapters._shared.injail import unix_client

MAX_BODY = 8 * 1024 * 1024
MAX_HEAD = 64 * 1024
# The request headers carried on to the server (MCP's own); every other one is dropped.
_PASSED = ("mcp-session-id", "mcp-protocol-version", "last-event-id")


# Returns: ``code`` as the command line Haskap's command check is shown (``language``).
def shown(code: str, language: str = "javascript") -> str:
    if language == "javascript":
        return f"node --input-type=module <<'JS'\n{code}\nJS"
    raise ValueError(f"no way to show {language} code to the check")


class Gate:

    # ``upstream`` is the relay socket reaching the server's port in the stack; ``path`` its
    # endpoint; ``tools`` what the host may call, ``code_tools`` {tool: the argument holding
    # its code}; ``token`` (a callable, read when a request comes) and ``token_param`` what
    # is added; ``risk`` is (command, cwd) -> (allowed, reason) or None, which refuses every
    # code call; ``emit`` records each refusal.
    def __init__(self, upstream: Path, *, path: str, tools, code_tools: dict, language: str,
                 token=None, token_param: str = "", risk=None, emit=None,
                 socket_dir: Path | None = None, socket_path: Path | None = None) -> None:
        self.upstream, self.path_ = Path(upstream), path
        self.tools, self.code_tools = frozenset(tools), dict(code_tools)
        self.language = language
        self.token, self.token_param = token, token_param
        self.risk, self.emit = risk, (emit or (lambda _e: None))
        # On a machine (harness.entries.remote_agent) at the path its run's jail binds
        # (``socket_path``, its folder the gate's own).
        if socket_path is not None:
            self._dir = Path(socket_path).parent
            from harness.runtime import file_lock
            file_lock.mkdir_private(self._dir, parents=True, exist_ok=True)
            self.path = Path(socket_path)
        else:
            self._dir = Path(tempfile.mkdtemp(prefix="hsg-", dir=socket_dir))
            self.path = self._dir / "g.sock"
        os.chmod(self._dir, 0o700)
        # (sock_compat.listen_private: bound privately, or Winsock's AF_UNIX on Windows.)
        from harness.runtime.sock_compat import listen_private

        self._srv = listen_private(str(self.path), 32)
        self._closed = threading.Event()
        threading.Thread(target=self._accept, daemon=True, name="stack-gate").start()

    def close(self) -> None:
        self._closed.set()
        with contextlib.suppress(OSError):
            self._srv.close()
        with contextlib.suppress(OSError):
            self.path.unlink()
        with contextlib.suppress(OSError):
            os.rmdir(self._dir)

    def _accept(self) -> None:
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            try:
                req = _read_request(conn)
            except ValueError as exc:
                _answer(conn, 400, {"error": str(exc)})
                return
            if req is None:
                return
            method, target, headers, body = req
            if target.split("?", 1)[0] != self.path_:
                _answer(conn, 404, {"error": "not this server's endpoint"})
                return
            if method != "POST":
                # No standalone event stream and no session to end: every answer comes with
                # its request.
                _answer(conn, 405, {"error": "only POST"})
                return
            try:
                msg = json.loads(body or b"null")
            except ValueError:
                _answer(conn, 400, {"error": "the body is not JSON"})
                return
            if not isinstance(msg, dict):
                # One message a request (MCP's Streamable HTTP since 2025-06-18).
                _answer(conn, 400, {"error": "one JSON-RPC message a request"})
                return
            refusal = self._refusal(msg)
            if refusal is not None:
                _answer(conn, 200, refusal)
                return
            self._carry(conn, headers, body)

    # Returns: The JSON-RPC answer refusing message ``m``, or None when it may go on.
    def _refusal(self, m: dict):
        if m.get("method") == "tools/call":
            params = m.get("params") if isinstance(m.get("params"), dict) else {}
            name = str(params.get("name") or "")
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if name not in self.tools:
                self.emit({"event": "adapter_control", "control": "stack_tool_refused",
                           "tool": name[:80], "reason": "not a tool its host may call"})
                return _rpc_error(m, -32601, f"Haskap does not offer the tool {name!r} here")
            if name in self.code_tools:
                code = args.get(self.code_tools[name])
                text = code if isinstance(code, str) else json.dumps(code)
                allowed, reason = (self.risk(shown(text, self.language), "/")
                                   if self.risk is not None
                                   else (False, "no safety check is connected"))
                if not allowed:
                    self.emit({"event": "adapter_control", "control": "stack_code_refused",
                               "tool": name, "reason": str(reason)[:300]})
                    return _rpc_tool_error(m, "Haskap's safety check did not allow this code: "
                                           f"{reason}")
        return None

    def _carry(self, conn: socket.socket, headers: dict, body: bytes) -> None:
        target = self.path_
        if self.token_param:
            token = (self.token() if callable(self.token) else "") or ""
            if not token:
                _answer(conn, 503, {"error": "the stack's server has no token yet"})
                return
            target += f"?{self.token_param}={quote(token, safe='')}"
        head = [f"POST {target} HTTP/1.1", "Host: 127.0.0.1",
                "Content-Type: application/json",
                "Accept: application/json, text/event-stream",
                f"Content-Length: {len(body)}", "Connection: close"]
        head += [f"{k}: {headers[k]}" for k in _PASSED if k in headers]
        try:
            up = unix_client.connect(str(self.upstream))
        except OSError:
            _answer(conn, 502, {"error": "the stack's server is not reachable"})
            return
        with up:
            up.sendall(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body)
            # The answer as the server gives it (JSON, or an event stream it ends itself).
            with contextlib.suppress(OSError):
                while True:
                    data = up.recv(1 << 16)
                    if not data:
                        break
                    conn.sendall(data)


# Returns: (method, target, {lower-cased header: value}, body) of the one request on
#   ``conn``, or None when it closed first.
# Errors: ValueError for a request too large or not HTTP.
def _read_request(conn: socket.socket):
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = conn.recv(1 << 14)
        if not chunk:
            if not buf:
                return None
            raise ValueError("the request ended early")
        buf += chunk
        if len(buf) > MAX_HEAD:
            raise ValueError("the request's head is too large")
    head, _, rest = buf.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split()
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        raise ValueError("not an HTTP request")
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    if "chunked" in headers.get("transfer-encoding", "").lower():
        raise ValueError("send the body with a Content-Length")
    try:
        length = int(headers.get("content-length") or 0)
    except ValueError as exc:
        raise ValueError("a bad Content-Length") from exc
    if length > MAX_BODY:
        raise ValueError("the request is too large")
    body = rest
    while len(body) < length:
        chunk = conn.recv(min(1 << 16, length - len(body)))
        if not chunk:
            raise ValueError("the request ended early")
        body += chunk
    return parts[0], parts[1], headers, body[:length]


def _answer(conn: socket.socket, status: int, obj) -> None:
    from http.client import responses

    data = json.dumps(obj).encode()
    with contextlib.suppress(OSError):
        conn.sendall((f"HTTP/1.1 {status} {responses.get(status, '')}\r\n"
                      "Content-Type: application/json\r\n"
                      f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n").encode()
                     + data)


def _rpc_error(m: dict, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": m.get("id"), "error": {"code": code, "message": message}}


# A tool's answer that is an error the model reads (MCP's isError), not a protocol error.
def _rpc_tool_error(m: dict, text: str) -> dict:
    return {"jsonrpc": "2.0", "id": m.get("id"),
            "result": {"content": [{"type": "text", "text": text}], "isError": True}}
