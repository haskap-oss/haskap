# tests/subscriptions/test_claude_compact_summary_turns.py
# Purpose: Checks that a Claude Code compaction inside a turn does not split that turn
#   when runtime_records reads the session transcript.
# Used by: pytest (scripts/run_tests.py collects it).
# After an automatic compaction the pinned Claude Code writes, inside the compacted
# turn, a compact_boundary system line and then its summary as a user line
# (isCompactSummary: true, content a string; observed with 2.1.285 against the
# stand-in). Read as a prompt, the summary would open a turn of its own and take the
# turn's StructuredOutput answer, so a resumed run could not take up an answer Claude
# Code had delivered (harness.subscription.runtime_records). The transcript here is
# synthetic, in the line shapes the pinned version writes.

from __future__ import annotations

import json

from harness.subscription import runtime_records as rr

PROMPT = "Do the task.\n\nREQUEST: implement the change."
ANSWER = {"implemented": True, "what_changed": "ceiling division"}


# Returns a synthetic transcript of one turn: prompt, a terminal tool call, a compaction
# boundary and summary, then the StructuredOutput answer.
def _lines() -> list[dict]:
    ts = "2026-10-13T08:00:0{}.000Z"
    return [
        {"type": "queue-operation", "operation": "enqueue"},
        {"type": "user", "uuid": "u1", "parentUuid": None, "promptId": "p-1",
         "timestamp": ts.format(0),
         "message": {"role": "user", "content": [{"type": "text", "text": PROMPT}]}},
        {"type": "assistant", "uuid": "a1", "timestamp": ts.format(1),
         "message": {"model": "claude-sonnet-5", "role": "assistant", "content": [
             {"type": "tool_use", "id": "toolu_t1", "name": "mcp__haskap__terminal",
              "input": {"command": "pytest -q"}}]}},
        {"type": "user", "uuid": "u2", "timestamp": ts.format(2), "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_t1", "content": "2 passed"}]}},
        # The compaction, as 2.1.285 records it in the transcript.
        {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
         "compactMetadata": {"trigger": "auto", "preTokens": 993083, "postTokens": 290},
         "logicalParentUuid": "u2", "parentUuid": None, "uuid": "s1", "timestamp": ts.format(3)},
        {"type": "user", "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
         "parentUuid": "s1", "uuid": "u3", "timestamp": ts.format(4),
         "message": {"role": "user", "content": (
             "This session is being continued from a previous conversation that ran out of "
             "context. The summary below covers the earlier portion of the conversation.\n\n"
             "The builder ran the tests.")}},
        {"type": "assistant", "uuid": "a2", "timestamp": ts.format(5),
         "message": {"model": "claude-sonnet-5", "role": "assistant", "content": [
             {"type": "tool_use", "id": "toolu_so", "name": "StructuredOutput", "input": ANSWER}]}},
        {"type": "user", "uuid": "u4", "timestamp": ts.format(6), "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_so",
             "content": "Structured output provided successfully"}]}},
        {"type": "last-prompt"},
    ]


# Checks that the transcript reads as one complete turn with the original prompt and the
# answer, for both claude-code and glm-coding.
def test_a_compact_summary_inside_a_turn_does_not_open_a_turn(tmp_path):
    path = tmp_path / "session.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in _lines()))
    turns = rr.turns_of("claude-code", path)
    assert len(turns) == 1, [t["prompt"][:40] for t in turns]
    (t,) = turns
    assert t["prompt"] == PROMPT
    assert t["complete"] and not t["problem"], t["problem"]
    assert json.loads(t["text"]) == ANSWER
    # The same for the GLM Coding Plan, which runs the same Claude Code.
    assert [x["text"] for x in rr.turns_of("glm-coding", path)] == [t["text"]]


# Checks that a real prompt after the compaction still opens a second, incomplete turn.
def test_a_second_real_prompt_after_a_compaction_still_opens_its_own_turn(tmp_path):
    lines = _lines()
    lines += [
        {"type": "user", "uuid": "u5", "promptId": "p-2", "timestamp": "2026-10-13T08:00:07.000Z",
         "message": {"role": "user", "content": [{"type": "text", "text": "Your answer did not "
                                                  "match; answer again."}]}},
        {"type": "assistant", "uuid": "a3", "timestamp": "2026-10-13T08:00:08.000Z",
         "message": {"model": "claude-sonnet-5", "content": [{"type": "text", "text": "ok"}]}},
    ]
    path = tmp_path / "session.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    turns = rr.claude_turns(path)
    assert [t["prompt"][:12] for t in turns] == [PROMPT[:12], "Your answer "]
    assert turns[0]["complete"] and json.loads(turns[0]["text"]) == ANSWER
    assert not turns[1]["complete"]
