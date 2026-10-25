# tests/subscriptions/test_codex_turn_binding.py
# Purpose: Checks that a Codex turn reads only its own app-server notifications.
# Used by: pytest (scripts/run_tests.py collects it).
# The app-server names the turn in every item, usage and error notification (turnId is
# required in the pinned 0.160.0's ItemStarted, ItemCompleted, ThreadTokenUsageUpdated
# and Error notifications; codex app-server generate-json-schema). A turn that ended on
# its time limit returns without waiting for the rest; what that turn still sends must
# not become the next turn's answer, request count (the request bound) or error. The
# app-server's side of stdio is in this process (PipeServer), so the order of what it
# writes is exact; the runtime's own reader thread reads it.

from __future__ import annotations

import json
import os
import threading
from types import SimpleNamespace

from harness.subscription.codex_runtime import AppServer

TID = "thread-1"


# In-process stand-in for the Codex app-server over two pipes. The first turn stays
# silent until interrupted and then sends its late message, usage, error and end; the
# second turn sends one request's usage and fails without a message.
class PipeServer:
    # Opens the pipes, exposes a process-like object for the runtime and starts the
    # serving thread.
    def __init__(self):
        a_r, a_w = os.pipe()
        b_r, b_w = os.pipe()
        self.proc = SimpleNamespace(stdin=os.fdopen(a_w, "w", buffering=1),
                                    stdout=os.fdopen(b_r, "r"), pid=0, poll=lambda: None)
        self._in, self._out = os.fdopen(a_r, "r"), os.fdopen(b_w, "w")
        self.turns = 0
        self.release = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    # Writes one JSON-RPC notification to the runtime's stdout pipe.
    def send(self, method: str, **params) -> None:
        self._out.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n")
        self._out.flush()

    # Sends a token usage notification of one request for the given turn.
    def _usage(self, turn: str) -> None:
        self.send("thread/tokenUsage/updated", threadId=TID, turnId=turn, tokenUsage={
            "total": {"inputTokens": 10, "outputTokens": 5},
            "last": {"inputTokens": 10, "outputTokens": 5}})

    # Serves turn/start and turn/interrupt requests until the runtime's stdin pipe
    # closes.
    def _serve(self) -> None:
        for line in self._in:
            msg = json.loads(line)
            if msg.get("method") == "turn/start":
                self.turns += 1
                turn = f"turn-{self.turns}"
                self._out.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                                            "result": {"turn": {"id": turn}}}) + "\n")
                self._out.flush()
                if self.turns == 1:
                    continue          # the first turn says nothing until interrupted
                # The second turn: one request, and its model fails without a message.
                self._usage(turn)
                self.send("error", threadId=TID, turnId=turn, willRetry=False,
                          error={"message": "second turn failed", "codexErrorInfo": "other"})
                self.send("turn/completed", threadId=TID, turn={
                    "id": turn, "status": "failed",
                    "error": {"message": "second turn failed", "codexErrorInfo": "other"}})
            elif msg.get("method") == "turn/interrupt":
                self._out.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}) + "\n")
                self._out.flush()
                # What the first turn sends after its time limit: its message,
                # a request's usage, an error, and its end.
                turn = msg["params"]["turnId"]
                self._usage(turn)
                self.send("item/completed", threadId=TID, turnId=turn, completedAtMs=1,
                          item={"type": "agentMessage", "id": "m1", "text": "THE FIRST TURN'S"})
                self.send("error", threadId=TID, turnId=turn, willRetry=False,
                          error={"message": "first turn's error", "codexErrorInfo": "first"})
                self.send("turn/completed", threadId=TID,
                          turn={"id": turn, "status": "interrupted", "error": None})

    # Closes the runtime's stdout pipe, which ends the runtime's reader.
    def close(self) -> None:
        self._out.close()


# Checks that the first turn's notifications sent after its time limit are not counted
# as the second turn's message, request, usage or error, and are recorded as foreign.
def test_a_timed_out_turns_late_notifications_are_not_the_next_turns(tmp_path):
    server = PipeServer()
    rt = AppServer(token="t", base_url="http://127.0.0.1:9", home=tmp_path, workdir=tmp_path)
    rt.proc = server.proc
    threading.Thread(target=rt._read, daemon=True).start()
    items: list = []
    rt.on_item = items.append
    try:
        first = rt.run_turn(TID, [{"type": "text", "text": "one"}], output_schema=None,
                            timeout=0.3)
        assert first.status == "failed" and first.error["codexErrorInfo"] == "haskapTimeout"
        second = rt.run_turn(TID, [{"type": "text", "text": "two"}], output_schema=None,
                             max_requests=1)
    finally:
        server.close()
    assert second.turn_id == "turn-2" and second.status == "failed"
    assert second.text == "", second.text
    assert second.requests == 1 and second.request_usage == [{"inputTokens": 10, "outputTokens": 5}]
    assert second.error["message"] == "second turn failed"
    assert items == [], "an earlier turn's message was reported as this turn's"
    # On the record: no message was this turn's, and what was skipped.
    assert (second.collection["source"], second.collection["messages"]) == ("none", 0)
    assert second.collection["turn_completed"] is True
    assert second.collection["foreign_updates"] == 4
    assert rt.boundary["collection"] == second.collection
    assert first.collection["turn_completed"] is False
