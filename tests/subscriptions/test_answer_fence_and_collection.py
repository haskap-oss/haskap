# tests/subscriptions/test_answer_fence_and_collection.py
# Purpose: Checks that a role's answer that is one fenced JSON block is read as its
#   answer, and that every plan call records how each of its turns' answers was
#   collected.
# Used by: pytest (scripts/run_tests.py collects it).
# A message that is exactly one fenced block (json or untagged) with only whitespace
# around it is read by schema.parse; JSON is never taken out of prose or out of one of
# several blocks. Without this a fenced answer costs another request for the answer
# alone. The runtime's collection (where the text came from, its length, whether the
# stream and the runtime's own record agree; no text, no credential) is kept in the
# audit's plan_call.runtime for every provider: the last turn's as collection and each
# turn's as turn_collections.

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel

from harness.subscription import schema
from tests.subscriptions.test_kimi_runtime import APPROACHES, _events, _run_role
from tests.support.kimi_world import reply_text


# Small answer schema for the parsing tests.
class Answer(BaseModel):
    answer: str
    n: int = 0


BODY = '{"answer": "yes", "n": 2}'


# Checks that bare JSON and one fenced block in its accepted variants parse.
@pytest.mark.parametrize("text", [
    BODY,
    f"```json\n{BODY}\n```",
    f"```\n{BODY}\n```",
    f"```JSON\n{BODY}\n```",
    f"\n\n  ```json\n{BODY}\n```  \n",
    f"```json\r\n{BODY}\r\n```",
    "```json\n{\n  \"answer\": \"multi\\nline\",\n  \"n\": 2\n}\n```",
    # A fence inside a JSON string is part of the answer, not a second block.
    "```json\n{\"answer\": \"run ```make``` first\", \"n\": 2}\n```",
])
def test_an_answer_that_is_one_json_block_is_read(text):
    out = schema.parse(Answer, text)
    assert out is not None and out.n == 2


# Checks that JSON in prose, in one of several blocks, in a non-JSON fence, in a broken
# fence or invalid JSON is refused.
@pytest.mark.parametrize("text", [
    f"Here it is:\n```json\n{BODY}\n```",
    f"```json\n{BODY}\n```\nHope this helps.",
    f"```json\n{BODY}\n```\n```json\n{BODY}\n```",
    f"```json\n{BODY}\n```\n\n```\n{BODY}\n```",
    f"```python\n{BODY}\n```",
    f"```json {BODY} ```",
    f"```json\n{BODY}",
    f"The answer is {BODY}.",
    "```json\n{\"answer\": \"yes\", \"n\": }\n```",
    "``json\n" + BODY + "\n``",
])
def test_json_is_never_taken_out_of_prose_or_one_of_several_blocks(text):
    assert schema.parse(Answer, text) is None


# Checks that a fenced answer on Kimi sign-in is taken from the one request and that the
# call's record carries its collection.
def test_a_fenced_answer_on_kimi_sign_in_needs_no_second_request(kimi, tmp_path, config):
    fenced = "```json\n" + json.dumps({"approaches": APPROACHES}, indent=2) + "\n```"
    kimi.world.script = lambda body, n: reply_text(fenced)
    kimi.sign_in()
    (out, _conv), _ledger, _b, run_dir = _run_role(tmp_path, config)
    assert out is not None and [a.id for a in out.approaches] == ["A1", "A2", "A3"]
    assert len(kimi.world.chat_requests()) == 1, "no request for the answer alone"
    [call] = _events(run_dir, "plan_call")
    assert call["requests"] == 1 and call["outcome"] == "ok"
    c = call["runtime"]["collection"]
    assert (c["source"], c["recorded_chars"], c["stream_matches_record"]) == (
        "record", len(fenced), True)
    assert call["runtime"]["turn_collections"] == [c]


# Checks that a call of two turns (a non-answer, then the answer) records both turns'
# collections in order, the last as collection.
def test_each_turn_of_a_call_has_its_collection_on_the_record(kimi, tmp_path, config):
    replies = iter(["Let me think about the approaches first.",
                    json.dumps({"approaches": APPROACHES})])
    kimi.world.script = lambda body, n: reply_text(next(replies))
    kimi.sign_in()
    (out, _conv), _ledger, _b, run_dir = _run_role(tmp_path, config)
    assert out is not None
    [call] = _events(run_dir, "plan_call")
    turns = call["runtime"]["turn_collections"]
    assert [t["recorded_chars"] for t in turns] == [
        len("Let me think about the approaches first."), len(json.dumps({"approaches": APPROACHES}))]
    assert all(t["source"] == "record" and t["stream_matches_record"] for t in turns)
    assert call["runtime"]["collection"] == turns[-1]


# Checks for each provider that _runtime_evidence keeps the collections and drops tokens
# and credentials.
@pytest.mark.parametrize("provider", ["kimi-code-signin", "chatgpt", "openai", "claude-code",
                                      "glm-coding"])
def test_every_providers_call_record_keeps_its_collection_and_nothing_secret(provider):
    from types import SimpleNamespace

    from harness.agents.sdk_stages import _runtime_evidence

    one = {"source": "agentMessage", "chars": 10}
    two = {"source": "record", "chars": 20}
    conv = SimpleNamespace(
        runtime={"collection": two, "max_output_tokens": 100, "token": "secret-xyz",
                 "credential": "k", "writable": "/somewhere"},
        turn_evidence=[{"collection": one, "sandbox": "bwrap"}, {"collection": two},
                       {"no": "collection"}])
    ev = _runtime_evidence(provider, conv)
    assert ev["collection"] == two and ev["turn_collections"] == [one, two]
    assert "secret-xyz" not in json.dumps(ev) and "credential" not in ev
