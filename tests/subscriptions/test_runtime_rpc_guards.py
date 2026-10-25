# tests/subscriptions/test_runtime_rpc_guards.py
# Purpose: Checks the JSON-RPC reader guards of the Codex and Claude runtimes: a line that
#   is not a JSON object is skipped instead of crashing the reader, request-id allocation
#   is locked so concurrent turns get distinct ids, and a request whose send fails leaves
#   no pending entry.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The runtimes' JSON-RPC clients are driven on their own: a fake process whose stdout
# yields crafted lines for the reader, and a stand-in send for the request path. No CLI
# and no network.

from __future__ import annotations

import queue
import threading
from types import SimpleNamespace

from harness.subscription import claude_runtime, codex_runtime
from harness.subscription.codex_runtime import RuntimeUnavailable


# Builds a bare AppServer with only what the reader and request path touch.
def _codex() -> codex_runtime.AppServer:
    a = codex_runtime.AppServer.__new__(codex_runtime.AppServer)
    a._pending = {}
    a._events = queue.Queue()
    a._next = 0
    a._tag = threading.Lock()
    return a


# A line that is not a JSON object is skipped, and a valid response after it still reaches
# its waiting request (the reader does not die on the bad line).
def test_codex_reader_skips_a_non_object_line_and_keeps_reading():
    a = _codex()
    a.proc = SimpleNamespace(stdout=iter([
        "5\n", '{"id": 1, "result": {"ok": true}}\n']))
    ev, box = threading.Event(), []
    a._pending[1] = (ev, box)
    a._read()
    assert ev.is_set() and box[0]["result"] == {"ok": True}


# Concurrent requests get distinct ids and neither is left pending when its send fails.
def test_codex_request_ids_are_distinct_under_concurrency():
    a = _codex()
    at_send = threading.Barrier(2)
    sent: list[int] = []

    def send(msg):
        # Both callers are here together: ids were allocated under the lock already.
        at_send.wait(timeout=5)
        sent.append(msg["id"])
        raise RuntimeUnavailable("the runtime is not running")

    a._send = send
    out: list = []

    def call():
        try:
            a.request("m", {}, timeout=5)
        except RuntimeUnavailable:
            out.append("raised")

    ts = [threading.Thread(target=call) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert out == ["raised", "raised"]
    assert sorted(sent) == [1, 2], sent
    assert a._pending == {}, "a request whose send failed left no pending entry"


# The Claude reader skips lines that are not JSON objects and queues only the dict events,
# then the end sentinel.
def test_claude_reader_skips_non_object_lines():
    cr = claude_runtime.ClaudeRuntime.__new__(claude_runtime.ClaudeRuntime)
    events: queue.Queue = queue.Queue()
    proc = SimpleNamespace(stdout=iter([
        b"[1, 2]\n", b"not json\n", b"42\n", b'{"type": "result"}\n']))
    cr._read(proc, events)
    got = []
    while True:
        item = events.get_nowait()
        got.append(item)
        if item is None:
            break
    assert got == [{"type": "result"}, None]
