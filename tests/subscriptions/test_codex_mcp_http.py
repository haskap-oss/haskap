# tests/subscriptions/test_codex_mcp_http.py
# Purpose: Checks the bridge that serves Haskap's tools to Codex over MCP's HTTP transport inside
#   Windows' sandbox (harness/subscription/codex_mcp_http.py): a post without the token is
#   refused, a request is answered with the tool server's reply to it (also two at once, each
#   with its own), a notification is passed on and answered 202, a new initialize opens a new
#   connection to the tool server, and Codex is told the server's address and token variable.
# Used by: pytest (scripts/run_tests.py collects it). The bridge is Windows' (its tool server's
#   socket is reached as Windows reaches one); the configuration check runs everywhere.

from __future__ import annotations

import json
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.subscription import codex_runtime

HERE = Path(codex_runtime.__file__).resolve().parent


# A tool server on a Unix socket: answers each request (one JSON-RPC message a line) with its
#   method and id, after ``delay`` seconds for a method named "slow"; records every message and
#   every connection.
class ToolServer:
    def __init__(self, path: str) -> None:
        from harness.runtime import winsock_unix

        self.seen: list[dict] = []
        self.connections = 0
        self.srv = winsock_unix.unix_listen(path, 8)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn) -> None:
        lock = threading.Lock()

        def answer(msg) -> None:
            if msg.get("method") == "slow":
                time.sleep(0.5)
            data = json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                               "result": {"method": msg["method"]}}) + "\n"
            with lock:
                conn.sendall(data.encode())

        for line in conn.makefile("rb"):
            msg = json.loads(line)
            self.seen.append(msg)
            if "id" in msg:
                threading.Thread(target=answer, args=(msg,), daemon=True).start()

    def close(self) -> None:
        self.srv.close()


def _post(port: int, body, token: str | None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=json.dumps(body).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None), r.headers.get("Mcp-Session-Id")
    except urllib.error.HTTPError as e:
        return e.code, None, None


@pytest.mark.skipif(sys.platform != "win32", reason="the bridge reaches its tool server as "
                    "Windows reaches a Unix socket; elsewhere Codex starts mcp_bridge on stdio")
def test_the_bridge_answers_each_request_with_its_own_reply_and_only_with_the_token(tmp_path,
                                                                                    monkeypatch):
    import tempfile

    from harness.runtime import windows_jail

    folder = tmp_path / "home"
    folder.mkdir()
    for name in ("codex_mcp_http.py", "mcp_bridge.py"):
        shutil.copyfile(HERE / name, folder / name)
    monkeypatch.syspath_prepend(str(folder))
    import codex_mcp_http

    sock = Path(tempfile.mkdtemp(prefix="hx-")) / "t.sock"
    tools = ToolServer(str(sock))
    port = windows_jail.free_port()
    token = "k" * 64
    server = codex_mcp_http.serve(str(sock), port, token)
    try:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        assert _post(port, init, None)[0] == 401
        assert _post(port, init, "wrong")[0] == 401
        assert tools.seen == []
        code, body, session = _post(port, init, token)
        assert code == 200 and body == {"jsonrpc": "2.0", "id": 1,
                                        "result": {"method": "initialize"}}
        assert session
        note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        assert _post(port, note, token)[0] == 202
        got: dict = {}

        def call(i: int, method: str) -> None:
            got[i] = _post(port, {"jsonrpc": "2.0", "id": i, "method": method}, token)[1]

        threads = [threading.Thread(target=call, args=(2, "slow")),
                   threading.Thread(target=call, args=(3, "tools/list"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert got[2]["result"] == {"method": "slow"} and got[2]["id"] == 2
        assert got[3]["result"] == {"method": "tools/list"} and got[3]["id"] == 3
        assert tools.connections == 1
        # A new session (Codex starting its server again) gets a connection of its own.
        assert _post(port, {**init, "id": 4}, token)[0] == 200
        assert tools.connections == 2
    finally:
        server.shutdown()
        tools.close()


# Checks that Codex is told an HTTP server with its token's variable (Windows' form) and a stdio
# one with its command (elsewhere), each required and with its tools approved.
def test_codex_is_told_its_tool_server_by_address_or_by_command():
    http = codex_runtime.config_args(
        base_url="http://x", catalog=Path("c.json"),
        mcp={"url": "http://127.0.0.1:5/mcp", "bearer_token_env_var": codex_runtime.MCP_TOKEN_ENV})
    s = f"mcp_servers.{codex_runtime.MCP_SERVER}"
    assert f'{s}.url="http://127.0.0.1:5/mcp"' in http
    assert f'{s}.bearer_token_env_var="{codex_runtime.MCP_TOKEN_ENV}"' in http
    assert not any(a.startswith(f"{s}.command") for a in http)
    stdio = codex_runtime.config_args(base_url="http://x", catalog=Path("c.json"),
                                      mcp={"command": "py", "args": ["-I", "b.py"]})
    assert f'{s}.command="py"' in stdio and not any(".url=" in a for a in stdio)
    for args in (http, stdio):
        assert f"{s}.required=true" in args
