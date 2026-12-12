# tests/subscriptions/test_kimi_turn_keeps_its_whole_answer.py
# Purpose: Checks that a Kimi Code turn's answer is every chunk the CLI streamed for it,
#   and that the next turn starts clean.
# Used by: pytest (scripts/run_tests.py collects it).
# The CLI sends a turn's agent_message_chunk updates before its answer to
# session/prompt, and one reader thread queues its output in order. The turn must read
# every queued chunk before it ends, even when the journal reads on each pass of the
# turn loop are slow, or a long answer loses its end and the next turn's text begins
# with it. The CLI's side of stdio is in this process (PipeCli), so the order of what it
# writes is exact: every chunk, the prompt's answer, then a usage report sent after the
# turn has settled. The runtime's own reader thread reads it.

from __future__ import annotations

import json
import os
import threading
import time
from types import SimpleNamespace

from harness.subscription.kimi_runtime import AcpRuntime

SID = "session-1"


# In-process stand-in for the CLI's end of the runtime's stdin and stdout and for its
# journal; answers each session/prompt with the next queued answer in 16-character
# chunks.
class PipeCli:
    # Opens the pipes, exposes a process-like object for the runtime and starts the
    # serving thread.
    def __init__(self, journal, answers: list[str]):
        a_r, a_w = os.pipe()
        b_r, b_w = os.pipe()
        self.proc = SimpleNamespace(stdin=os.fdopen(a_w, "w", buffering=1),
                                    stdout=os.fdopen(b_r, "r"), pid=0, poll=lambda: None)
        self._in, self._out = os.fdopen(a_r, "r"), os.fdopen(b_w, "w")
        self.journal, self.answers, self.turn = journal, list(answers), 0
        threading.Thread(target=self._serve, daemon=True).start()

    # Writes one JSON line to the runtime's stdout pipe (flushed by the caller).
    def _send(self, msg: dict) -> None:
        self._out.write(json.dumps(msg) + "\n")

    # Appends one record to the journal file.
    def _record(self, **r) -> None:
        with open(self.journal, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(r) + "\n")

    # Answers each session/prompt: journal records, every chunk, the prompt's answer,
    # then a usage update, flushed together.
    def _serve(self) -> None:
        for line in self._in:
            msg = json.loads(line)
            if msg.get("method") != "session/prompt":
                continue
            text, turn = self.answers.pop(0), self.turn
            self.turn += 1
            self._record(type="turn.prompt", turnId=turn, input=msg["params"]["prompt"])
            self._record(type="llm.request")
            for i in range(0, len(text), 16):
                self._send({"jsonrpc": "2.0", "method": "session/update", "params": {
                    "sessionId": SID, "update": {"sessionUpdate": "agent_message_chunk",
                                                 "content": {"type": "text", "text": text[i:i + 16]}}}})
            self._record(type="context.append_loop_event", event={
                "type": "content.part", "turnId": str(turn), "part": {"type": "text", "text": text}})
            self._record(type="turn.ended", turnId=turn, reason="completed")
            self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {"stopReason": "end_turn"}})
            # Sent once the turn has settled, as the CLI's context report is.
            self._send({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": SID, "update": {"sessionUpdate": "usage_update", "used": 1, "size": 2}}})
            self._out.flush()

    # Closes the runtime's stdout pipe.
    def close(self) -> None:
        self._out.close()


# Builds an AcpRuntime wired to a PipeCli whose journal reads sleep journal_pass_seconds
# on every pass.
# Returns: The runtime and the PipeCli.
def _runtime(tmp_path, answers: list[str], *, journal_pass_seconds: float):
    rt = AcpRuntime(instructions="x")
    cli = PipeCli(tmp_path / "wire.jsonl", answers)
    rt.proc = cli.proc
    threading.Thread(target=rt._read, daemon=True).start()
    rt.journal = lambda thread_id: cli.journal
    rt.interrupt = lambda *a, **k: None
    read = rt._new_lines

    # Reads new journal lines after a delay.
    def slow_new_lines(thread_id, offset):
        # Reading the journal takes time on every pass of the turn loop.
        time.sleep(journal_pass_seconds)
        return read(thread_id, offset)

    rt._new_lines = slow_new_lines
    return rt, cli


# Checks that an 11 kB answer is read whole from the stream and that the second turn's
# text is only its own answer.
def test_a_long_answer_arrives_whole_and_the_next_turn_starts_clean(tmp_path):
    first = json.dumps({"approaches": [{"id": f"A{i}", "overview": "x" * 3800} for i in (1, 2, 3)],
                        "note": None})
    second = json.dumps({"answer": "only this"})
    rt, cli = _runtime(tmp_path, [first, second], journal_pass_seconds=0.002)
    try:
        out = rt.run_turn(SID, [{"type": "text", "text": "go"}], output_schema=None)
        assert out.status == "completed"
        assert out.text == first, (len(out.text), len(first))
        assert json.loads(out.text)["approaches"][2]["id"] == "A3"
        # Every chunk was read up to the answer: the stream alone is whole.
        assert out.collection["streamed_chars"] == len(first)
        assert out.collection["stream_matches_record"] is True
        out2 = rt.run_turn(SID, [{"type": "text", "text": "again"}], output_schema=None)
        assert out2.text == second, out2.text[:120]
        assert out2.collection["streamed_chars"] == len(second)
        assert out2.collection["stream_matches_record"] is True
    finally:
        cli.close()
