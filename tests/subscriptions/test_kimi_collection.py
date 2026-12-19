# tests/subscriptions/test_kimi_collection.py
# Purpose: Checks that a Kimi Code turn's answer is exactly its own (every piece the CLI
#   sent for it, nothing of another turn's) whatever the timing, cancellation, time
#   limit or CLI exit.
# Used by: pytest (scripts/run_tests.py collects it).
# How it is collected (harness/subscription/kimi_runtime.py): one thread reads the CLI's
# output in order and binds each session/update to the prompt it belongs to (the oldest
# unanswered prompt of its session: the CLI runs one turn at a time and sends a turn's
# updates before its answer to the prompt); the prompt's answer is queued behind them,
# and the turn reads up to its own answer. A completed turn's text is then the message
# the CLI recorded for it (content.part of that turn, after its turn.ended); the stream
# is its progress and is checked against it. These tests drive the stand-in CLI
# (tests/support/kimi_cli_standin.py, whose switches shape the stream) and, where marked
# toolchain, the pinned Kimi Code CLI 2.1.1, against the stand-in Kimi account; nothing
# leaves 127.0.0.1.

from __future__ import annotations

import json
import shutil
import sys
import threading
import time

import pytest

from harness.subscription import broker
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call, reply_text

MODEL = "kimi-code/kimi-for-coding"
SCHEMA = {"type": "object"}
CLIS = ["standin", pytest.param("pinned", marks=[pytest.mark.toolchain, needs_real_cli()])]


# Returns a synthetic structured answer of at least size characters: approaches with
# long fields, quotes, newlines and non-ASCII text, so pieces end inside escapes and
# multi-byte characters, ending with an "THE-END" approach.
def research_answer(tag: str = "", size: int = 12_500) -> str:
    body = ("Steps: parse the \"sketch\" → constrain → extrude; edge cases: ε-tolerances, "
            "naïve offsets, 0.1 mm fillets.\n")
    out = {"approaches": [], "note": tag}
    i = 0
    while len(json.dumps(out, ensure_ascii=False)) < size:
        n = len(out["approaches"]) % 3 + 1
        out["approaches"].append({"id": f"A{n}", "part": i, "overview": body * 6,
                                  "risks": [f"risk {i}.{k} “quoted”" for k in range(5)]})
        i += 1
    out["approaches"].append({"id": "A3", "part": "end", "overview": "THE-END"})
    return json.dumps(out, ensure_ascii=False)


# Opens a Kimi Code broker session, resuming resume when given, with its items
# collected.
# Returns: The session, the items list and the open result.
def _session(resume: str = ""):
    s = broker.Session(provider=broker.KIMI, model=MODEL, instructions="Answer.",
                       tools_socket=None)
    items: list = []
    s.on_item = items.append
    opened = s.open(resume_thread=resume) if resume else s.open()
    return s, items, opened


# Runs one session turn with an object schema.
def _turn(s, text, **kw):
    return s.turn(text=text, images=[], output_schema=SCHEMA, **kw)


# Sets the stand-in CLI switch name to value, or removes it when value is None.
def _switch(kimi, name: str, value: str | None) -> None:
    p = kimi.switches / name
    if value is None:
        p.unlink(missing_ok=True)
    else:
        p.write_text(value, encoding="utf-8")


# Sets the stand-in reply for each prompt by a word found in the latest user message
# that has one (the pinned CLI adds user messages of its own, such as a date reminder).
def _script(kimi, answers: dict[str, dict]):
    # Stand-in Kimi reply for _script; "{}" when no word matches.
    def script(body, n):
        for m in reversed(body["messages"]):
            if m["role"] != "user":
                continue
            content = m["content"]
            text = content if isinstance(content, str) else json.dumps(content)
            for word, reply in answers.items():
                if word in text:
                    return reply
        return reply_text("{}")
    kimi.world.script = script


# Checks that a 12 kB answer sent in small pieces arrives whole from the record, matches
# the stream, and the next turn's text is only its own.
@pytest.mark.parametrize("cli", CLIS)
def test_a_long_answer_in_many_pieces_arrives_whole_and_the_next_turn_is_clean(kimi, cli):
    if cli == "pinned":
        kimi.real()
    first, second = research_answer("first"), json.dumps({"answer": "only the second"})
    assert len(first) >= 12_000
    _switch(kimi, "chunk", "7")
    _script(kimi, {"FIRST": {**reply_text(first), "piece": 7},
                   "SECOND": {**reply_text(second), "piece": 5}})
    kimi.sign_in()
    s, items, _ = _session()
    try:
        a = _turn(s, "FIRST: research")
        b = _turn(s, "SECOND: again")
    finally:
        s.close()
    assert a["status"] == "completed" and a["text"] == first, (len(a["text"]), len(first))
    assert json.loads(a["text"])["approaches"][-1]["overview"] == "THE-END"
    assert a["collection"]["source"] == "record" and a["collection"]["stream_matches_record"]
    assert a["collection"]["streamed_chars"] == len(first)
    assert b["status"] == "completed" and b["text"] == second
    assert [i["text"] for i in items if i["type"] == "agentMessage"] == [first, second]


# Checks that a last piece sent well after the rest is still part of its turn.
def test_a_delayed_last_piece_is_part_of_its_turn(kimi):
    answer = research_answer("late end")
    _switch(kimi, "chunk", "64")
    _switch(kimi, "final-delay", "1.5")
    kimi.world.script = lambda body, n: reply_text(answer)
    kimi.sign_in()
    s, _, _ = _session()
    try:
        out = _turn(s, "go")
        _switch(kimi, "final-delay", None)
        kimi.world.script = lambda body, n: reply_text('{"n": 2}')
        nxt = _turn(s, "next")
    finally:
        s.close()
    assert out["text"] == answer and nxt["text"] == '{"n": 2}'


# Checks that when the stream loses its last piece the answer is the recorded message,
# whole, and the disagreement is kept on the collection.
def test_the_clis_record_is_the_answer_when_the_stream_lost_its_end(kimi):
    answer = research_answer("recorded")
    _switch(kimi, "chunk", "50")
    _switch(kimi, "drop-tail", "1")
    _switch(kimi, "record-delay", "1.0")
    kimi.world.script = lambda body, n: reply_text(answer)
    kimi.sign_in()
    s, _, _ = _session()
    try:
        out = _turn(s, "go")
    finally:
        s.close()
    assert out["status"] == "completed" and out["text"] == answer
    c = out["collection"]
    assert c["source"] == "record" and c["turn_ended"] == "completed"
    assert c["stream_matches_record"] is False and c["streamed_chars"] < len(answer)


# Checks that a piece sent after the CLI answered a prompt does not become the next
# turn's answer.
def test_pieces_sent_after_an_answer_never_enter_the_next_turn(kimi):
    _switch(kimi, "late-chunk", "LEFTOVER")
    kimi.world.script = lambda body, n: reply_text(json.dumps({"turn": n}))
    kimi.sign_in()
    s, _, _ = _session()
    try:
        a = _turn(s, "one")
        _switch(kimi, "late-chunk", None)
        b = _turn(s, "two")
    finally:
        s.close()
    assert a["text"] == '{"turn": 1}' and b["text"] == '{"turn": 2}'
    assert a["collection"]["source"] == b["collection"]["source"] == "record"


# Checks that a step of text then a tool call, and a final step of JSON, stay in their
# turn: the answer is the last step's JSON, the words are recorded before it, and the
# next turn holds neither.
def test_text_and_tool_calls_interleaved_stay_in_their_turn(kimi):
    import tempfile
    from pathlib import Path

    from tests.subscriptions.test_kimi_runtime import Tools

    where = Path(tempfile.mkdtemp(prefix="kt-", dir=None if sys.platform == "win32" else "/tmp"))
    tools = Tools(where)

    # Stand-in Kimi reply: words and a check call, then the answer; the second prompt
    # gets its own answer.
    def script(body, n):
        acted = any(m.get("role") == "tool" for m in body["messages"])
        if "SECOND" in json.dumps(body["messages"][-1]):
            return reply_text('{"second": true}')
        if not acted:
            return {**reply_call("mcp__haskap__check", {"note": "x"}), "text": "Checking first. ",
                    "piece": 4}
        return {**reply_text('{"answer": "CODE-XYZ"}'), "piece": 3}

    kimi.world.script = script
    kimi.sign_in()
    s = broker.Session(provider=broker.KIMI, model=MODEL, instructions="Use check.",
                       tools_socket=tools.path)
    items: list = []
    s.on_item = items.append
    try:
        s.open()
        a = _turn(s, "FIRST")
        b = _turn(s, "SECOND")
    finally:
        s.close()
        tools.close()
        shutil.rmtree(where, ignore_errors=True)
    # The answer is the last step's JSON (kimi_runtime.answer_step);
    # the words said with the tool call are on the record before it.
    assert a["text"] == '{"answer": "CODE-XYZ"}'
    assert [i["text"] for i in items if i["type"] == "agentMessage"][:2] == [
        "Checking first.", '{"answer": "CODE-XYZ"}']
    calls = [i for i in items if i["type"] == "mcpToolCall"]
    assert [(c["tool"], c["status"]) for c in calls] == [("check", "completed")]
    assert "CODE-XYZ" not in b["text"] and b["text"] == '{"second": true}'
    assert tools.calls == [{"name": "check", "arguments": {"note": "x"}}]


# Checks that the history session/load replays is no turn's: the resumed turn's answer
# and stream are only its own.
@pytest.mark.parametrize("cli", CLIS)
def test_a_resumed_session_answers_only_its_new_turn(kimi, cli):
    if cli == "pinned":
        kimi.real()
    first = research_answer("before the reconnect", size=3000)
    _script(kimi, {"FIRST": {**reply_text(first), "piece": 11},
                   "SECOND": reply_text('{"after": "reconnect"}')})
    kimi.sign_in()
    s, _, opened = _session()
    try:
        a = _turn(s, "FIRST")
    finally:
        s.close()
    s2, items, again = _session(resume=opened["thread_id"])
    try:
        assert again["resumed"]
        b = _turn(s2, "SECOND")
    finally:
        s2.close()
    assert a["text"] == first
    assert b["status"] == "completed" and b["text"] == '{"after": "reconnect"}'
    assert [i["text"] for i in items if i["type"] == "agentMessage"] == [b["text"]]
    # The replayed history (read before the CLI answered ``session/load``)
    # was no turn's: this turn's stream is exactly its own.
    assert b["collection"]["foreign_updates"] >= 2
    assert b["collection"]["stream_matches_record"] is True


# Checks that a turn cancelled mid-stream ends interrupted with a prefix of the answer
# and the next turn is clean.
@pytest.mark.parametrize("cli", CLIS)
def test_a_turn_cancelled_mid_stream_ends_and_the_next_is_clean(kimi, cli):
    if cli == "pinned":
        kimi.real()
    long = research_answer("cancelled")
    _switch(kimi, "chunk", "40")
    _switch(kimi, "chunk-delay", "0.02")
    _script(kimi, {"FIRST": {**reply_text(long), "piece": 40, "pause": 0.02},
                   "SECOND": reply_text('{"clean": true}')})
    kimi.sign_in()
    s, _, _ = _session()
    stop = threading.Event()
    threading.Timer(1.5, stop.set).start()
    try:
        t0 = time.monotonic()
        a = _turn(s, "FIRST", cancelled=stop.is_set)
        took = time.monotonic() - t0
        _switch(kimi, "chunk-delay", None)
        b = _turn(s, "SECOND")
    finally:
        s.close()
    assert a["status"] == "interrupted" and took < 30
    assert long.startswith(a["text"]) and len(a["text"]) < len(long)
    assert b["status"] == "completed" and b["text"] == '{"clean": true}'


# Checks that a turn past its time limit fails with haskapTimeout and the next turn is
# clean.
def test_a_turn_out_of_time_mid_stream_fails_on_time_and_the_next_is_clean(kimi):
    long = research_answer("timed out")
    _switch(kimi, "chunk", "40")
    _switch(kimi, "chunk-delay", "0.02")
    _script(kimi, {"FIRST": reply_text(long), "SECOND": reply_text('{"clean": 2}')})
    kimi.sign_in()
    s, _, _ = _session()
    try:
        a = _turn(s, "FIRST", timeout=1.0)
        _switch(kimi, "chunk-delay", None)
        b = _turn(s, "SECOND")
    finally:
        s.close()
    assert a["status"] == "failed" and a["failure"]["code"] == "haskapTimeout"
    assert long.startswith(a["text"]) and len(a["text"]) < len(long)
    assert b["status"] == "completed" and b["text"] == '{"clean": 2}'


# Checks that a CLI exiting mid-answer ends the turn at once with haskapRuntimeExited
# and what arrived, and a later turn on the session fails at once too.
def test_a_cli_that_exits_mid_stream_ends_the_turn_at_once(kimi):
    long = research_answer("exit")
    _switch(kimi, "chunk", "100")
    _switch(kimi, "exit-mid-stream", "1")
    kimi.world.script = lambda body, n: reply_text(long)
    kimi.sign_in()
    s, _, _ = _session()
    try:
        t0 = time.monotonic()
        a = _turn(s, "go")
        b = _turn(s, "again")
        took = time.monotonic() - t0
    finally:
        s.close()
    assert a["status"] == "failed" and a["failure"]["code"] == "haskapRuntimeExited"
    assert long.startswith(a["text"]) and 0 < len(a["text"]) < len(long)
    assert b["status"] == "failed" and b["text"] == ""
    assert took < 10
