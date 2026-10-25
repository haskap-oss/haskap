# harness/agents/reply_stream.py
# Purpose: Writes the Task Planner's reply to the turn's stream file as the model produces it.
# Used by: harness.cli (for_turn, finish); the ReplyStream it yields is passed through
#   harness.agents.spec to harness.agents.roles, which registers it as a token callback.
#
# The file format is harness.decide.turn_stream. The spec role's model client
# streams (LLM(stream=True)) when its route streams through the egress proxy, and
# the conversation hands each chunk to ReplyStream (the SDK's token_callbacks).
# From each chunk it takes only what is said to the person: the reply argument of
# the finish tool call, decoded from the argument fragments as they arrive
# (turn_stream.FieldText), and plain assistant text with any inline <think>
# section removed. Reasoning content, thinking blocks and every other tool call or
# finish field are never read. Segments from different answers are separated by a
# blank line. An answer abandoned part-way (the request failed mid-stream and the
# SDK sent it again) is taken back out of the draft: a new attempt line with
# reason "retry", then the text of the answers that had finished. Nothing here
# fails a turn: an unreadable chunk is skipped, and after a write error the
# stream file is given up while the turn goes on.

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from harness.decide import turn_stream

FINISH = "finish"
REPLY = "reply"


# One tool call being streamed: its id, name, order, and the decoded reply argument.
class _Call:
    # Starts a call record with an empty reply decoder.
    def __init__(self, call_id: str, name: str, serial: int):
        self.id, self.name, self.serial = call_id, name, serial
        self.reply = turn_stream.FieldText(REPLY)


# The token callback of one turn: user-facing text into writer. broken is set after the
# first write error, after which nothing more is written. The draft state is reset at each
# attempt.
class ReplyStream:
    # Binds the stream to a turn_stream.Writer and starts an empty draft.
    def __init__(self, writer: turn_stream.Writer):
        self.writer = writer
        self.broken = False
        self._reset()

    # Starts a new draft: no calls, no answers and no text kept.
    def _reset(self) -> None:
        self._calls: dict[int, _Call] = {}
        self._serial = 0
        self._answers = 0
        self._last: Any = None
        self._wrote = False
        self._text = turn_stream.HiddenSections()
        # The text of this attempt's finished answers, and of the one in
        # progress: an answer abandoned part-way (the SDK retried its
        # request) is taken back out of the draft, the finished ones kept.
        self._kept = ""
        self._current: list[str] = []
        self._open = False
        self._answer_id: Any = None

    # -------------------------------------------------- what the turn says

    # Starts a new agent attempt: resets the draft and writes an attempt line saying whether
    # its text will stream. Called by the role before its first request.
    def attempt(self, streamed: bool, reason: str = "") -> None:
        self._reset()
        self._write(lambda w: w.attempt(streamed, reason))

    # Writes the turn's end line with outcome.
    def end(self, outcome: str) -> None:
        self._write(lambda w: w.end(outcome))

    # Closes the writer; errors are suppressed.
    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.writer.close()

    # -------------------------------------------------- the SDK's callback

    # The SDK token callback: reads one chunk; any exception is swallowed so a draft never
    # breaks the answer.
    def __call__(self, chunk: Any) -> None:
        try:
            self._chunk(chunk)
        except Exception:  # noqa: BLE001 - a draft never breaks the answer
            return

    # Reads one streamed chunk: assistant text, tool-call fragments, and the end of an answer.
    # Side effects: writes deltas; at a finish_reason, flushes the held-back text and the file.
    def _chunk(self, chunk: Any) -> None:
        choices = getattr(chunk, "choices", None) or []
        self._begins(getattr(chunk, "id", None) or None, choices)
        for choice in choices:
            delta = getattr(choice, "delta", None)
            if delta is not None:
                content = getattr(delta, "content", None)
                if isinstance(content, str) and content:
                    self._open = True
                    self._say(("text", self._answers), self._text.feed(content))
                for tc in getattr(delta, "tool_calls", None) or []:
                    self._open = True
                    self._tool_call(tc)
            if getattr(choice, "finish_reason", None):
                # The end of this answer: what a cut-off tag held back, and
                # everything gathered, onto the file before the tools run.
                self._say(("text", self._answers), self._text.end())
                self._answers += 1
                self._kept += "".join(self._current)
                self._current, self._open, self._answer_id = [], False, None
                self._write(lambda w: w.flush())

    # Detects a chunk that opens a new answer: a new response id, or the assistant role
    # announced with nothing yet said. When an answer was still open, it was abandoned (the SDK
    # retried the request), so the draft restarts: an attempt line with reason "retry" and the
    # text of the finished answers. Resets the tool calls and text filter for the new answer.
    def _begins(self, chunk_id: Any, choices: list) -> None:
        delta = getattr(choices[0], "delta", None) if choices else None
        fresh = (delta is not None and getattr(delta, "role", None) == "assistant"
                 and not getattr(delta, "content", None)
                 and not getattr(delta, "tool_calls", None))
        if not ((chunk_id is not None and chunk_id != self._answer_id) or fresh):
            return
        if self._open:
            kept = self._kept
            self._current, self._open = [], False
            self._write(lambda w: w.attempt(True, "retry"))
            if kept:
                self._write(lambda w: w.delta(kept))
            self._last, self._wrote = ("kept",), bool(kept)
        self._answer_id = chunk_id
        self._calls = {}
        self._text = turn_stream.HiddenSections()

    # Reads one tool-call fragment; only the finish call's reply argument is written. A fragment
    # with a different id or name at the same index starts a new call.
    def _tool_call(self, tc: Any) -> None:
        index = _get(tc, "index")
        index = index if isinstance(index, int) else 0
        fn = _get(tc, "function")
        name = _get(fn, "name") or ""
        call_id = _get(tc, "id") or ""
        cur = self._calls.get(index)
        if cur is None or (call_id and cur.id and call_id != cur.id) or (
                name and cur.name and name != cur.name):
            self._serial += 1
            cur = self._calls[index] = _Call(call_id, name, self._serial)
        cur.id, cur.name = cur.id or call_id, cur.name or name
        args = _get(fn, "arguments")
        if cur.name == FINISH and isinstance(args, str) and args:
            self._say(("reply", cur.serial), cur.reply.feed(args))
        elif args or name:
            self._last = ("tool", cur.serial)

    # Appends text to the draft and the file, with a blank line before it when it comes from
    # another source than the last text written.
    def _say(self, source: Any, text: str) -> None:
        if not text:
            return
        if source != self._last and self._wrote:
            text = "\n\n" + text.lstrip("\n")
        self._last, self._wrote = source, True
        self._current.append(text)
        self._write(lambda w: w.delta(text))

    # Calls act on the writer; an OSError or ValueError marks the stream broken and later
    # writes are skipped.
    def _write(self, act) -> None:
        if self.broken:
            return
        try:
            act(self.writer)
        except (OSError, ValueError):
            self.broken = True


# Reads name from a dict or an object attribute; None when obj is None or lacks it.
def _get(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


# Opens the reply stream of the agent turn a person's message started (the session's
# running operation, whose id is the turn's).
# Returns: a context manager yielding the ReplyStream, or None for a session with no such
#   turn (harness spec in a terminal) or when the file cannot be opened; the turn runs the
#   same without a draft.
# Errors: re-raises whatever the body raises, after writing end "stopped" for a
#   cancellation or "failed" for any other exception.
# Side effects: closes the stream on exit. A normal exit writes no end line: the caller
#   calls finish(stream, session) once the session is saved.
@contextlib.contextmanager
def for_turn(session, tickets_root: Path) -> Iterator[ReplyStream | None]:
    op = session.operation or {}
    stream = None
    if op.get("state") == "running" and op.get("id"):
        try:
            stream = ReplyStream(turn_stream.Writer(tickets_root, session.session_id,
                                                    str(op["id"])))
        except (OSError, ValueError):
            stream = None
    try:
        yield stream
    except asyncio.CancelledError:
        if stream is not None:
            stream.end("stopped")
        raise
    except BaseException:
        if stream is not None:
            stream.end("failed")
        raise
    finally:
        if stream is not None:
            stream.close()


# Ends a turn whose last session save is done: "answered" when the person has the agent's
# message, else "unanswered" (a task the harness did not accept in the attempts allowed).
def finish(stream: ReplyStream | None, session) -> None:
    if stream is not None:
        stream.end("unanswered" if session.needs_agent else "answered")
