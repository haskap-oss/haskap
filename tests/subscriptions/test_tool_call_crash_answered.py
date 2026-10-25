# tests/subscriptions/test_tool_call_crash_answered.py
# Purpose: Checks that a tool call whose guard or tool raises an unexpected exception is
#   still answered (a JSON-RPC error), so the runtime does not wait for its timeout.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from harness.subscription import tool_server


# A call that raises RuntimeError: the answer carries the request's id and error -32603.
def test_a_crashing_call_gets_an_error_answer():
    # Stands in for ToolServer.call raising as a broken tool would.
    def call(name, arguments, call_id=""):
        raise RuntimeError("boom")

    server = SimpleNamespace(call=call)
    msg = {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
           "params": {"name": "read_file", "arguments": {}}}
    out = tool_server.ToolServer._handle(server, msg)
    assert out["id"] == 7 and out["error"]["code"] == -32603
    assert "RuntimeError" in out["error"]["message"]


# A call that returns is answered with its result as before.
def test_a_normal_call_is_answered_with_its_result():
    server = SimpleNamespace(call=lambda name, arguments, call_id="": {"content": [],
                                                                         "isError": False})
    out = tool_server.ToolServer._handle(server, {"id": 1, "method": "tools/call", "params": {}})
    assert out == {"jsonrpc": "2.0", "id": 1, "result": {"content": [], "isError": False}}
