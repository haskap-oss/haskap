# tests/subscriptions/test_tool_server_bad_lines.py
# Purpose: Checks that a role session's MCP connection answers a line that is JSON but not
#   an object (error -32600, id null) and a request whose params are not an object (error
#   -32602), calls and records nothing for them, and goes on serving the same connection.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The server is a ToolServer without a conversation (only what serving a connection
# reads), served over a socket pair; its call method records what it is asked.

from __future__ import annotations

import json
import socket
import threading

from harness.subscription import tool_server


# A ToolServer that serves connections without a conversation; asked lists every call.
def _server():
    s = object.__new__(tool_server.ToolServer)
    s._closed, s._conns, s._conns_lock, s.calls = False, set(), threading.Lock(), []
    s.asked = []
    s.call = lambda name, arguments, call_id="": s.asked.append(name) or {"content": [], "isError": False}
    return s


# Checks the answers, in order, to lines that are not request objects, then that a ping on
# the same connection is still answered and that nothing was called.
def test_lines_that_are_not_objects_are_answered_and_the_connection_goes_on():
    server = _server()
    ours, theirs = socket.socketpair()
    errors = []
    t = threading.Thread(target=lambda: _catch(errors, server._one, theirs), daemon=True)
    t.start()
    lines = ['[{"jsonrpc": "2.0", "id": 9, "method": "ping"}]', "7", '"id method"', "null",
             '{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": [1]}',
             '{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": "read_file"}',
             '{"jsonrpc": "2.0", "id": 3, "method": "ping"}']
    f = ours.makefile("rwb")
    got = []
    ours.settimeout(10)
    for line in lines:
        f.write(line.encode() + b"\n")
        f.flush()
        got.append(json.loads(f.readline() or b"null"))
    assert [g and g.get("error", {}).get("code") for g in got[:4]] == [-32600] * 4, got
    assert all(g["id"] is None for g in got[:4])
    assert got[4] == {"jsonrpc": "2.0", "id": 1,
                      "error": {"code": -32602, "message": "params is not an object"}}
    assert got[5]["id"] == 2 and got[5]["error"]["code"] == -32602
    assert got[6] == {"jsonrpc": "2.0", "id": 3, "result": {}}
    assert server.asked == [] and server.calls == []
    f.close()
    ours.close()
    t.join(10)
    assert errors == [], errors


# Runs fn(*args) and keeps the exception it raises, if any.
def _catch(errors: list, fn, *args) -> None:
    try:
        fn(*args)
    except Exception as exc:  # noqa: BLE001 - reported by the test
        errors.append(repr(exc))
