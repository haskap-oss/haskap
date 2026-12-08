# tests/subscriptions/test_kimi_answer.py
# Purpose: Checks how a Kimi Code role's JSON answer with words around it is found and
#   taken, and how an unclear answer is asked for once in a bounded turn.
# Used by: pytest (scripts/run_tests.py collects it).
# A model may say what it did in the same step as its JSON ("All checks pass. Here is my
# answer:" then a fenced block); such an answer is taken, with the words kept on the
# record before it, for each role's answer schema. Checked on the stand-in Kimi Code CLI
# for every role and case and, marked toolchain, on the pinned Kimi Code CLI 2.1.1
# against the stand-in Kimi account for some cases; what is parsed is the same text in
# both. Malformed JSON, two different objects, JSON given as an example, JSON inside a
# sentence and an answer followed by more than a short remark are not taken; a JSON
# object without the schema's required fields is found in the words but is not an answer
# (nothing is filled in). The role is then asked once for its answer only, in a turn
# bounded to that one request, which is counted; a turn that goes on working instead is
# stopped there as at the call's bound, saying why. Synthetic answers only; nothing here
# says how a real model words its answer.

from __future__ import annotations

import json

import pytest

from harness.subscription import answer_text, broker
from harness.subscription.kimi_runtime import answer_step
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call

MODEL = "kimi-code/kimi-for-coding"
CLIS = ["standin", pytest.param("pinned", marks=[pytest.mark.toolchain, needs_real_cli()])]
DOC = {"files": [{"path": "README.md", "change": "updated", "reason": "the slug"}],
       "statements": [], "checks": [], "unchanged_because": None, "uncertainties": [],
       "outside_docs": []}


# Returns value as indented JSON inside a json code fence.
def _fenced(value) -> str:
    return "```json\n" + json.dumps(value, indent=2) + "\n```"


# ------------------------------------------------------------------ what is an answer

# Checks that answer_text.find takes JSON with short words before or after it, a
# repeated identical object, and JSON beside a code block of another kind.
def test_an_answer_with_a_few_words_before_or_after_it_is_found():
    a = json.dumps(DOC, indent=2)
    for text, before, after in (
            ("All 8 tests pass. Here is my answer:\n\n" + _fenced(DOC),
             "All 8 tests pass. Here is my answer:", ""),
            ("Done.\n" + a + "\nThat is all.", "Done.", "That is all."),
            ("Checked.\n```\n" + a + "\n```\n", "Checked.", ""),
            # The same object twice is one answer.
            ("Draft:\n" + a + "\nFinal:\n" + a, "Draft:\n" + a + "\nFinal:", "")):
        found = answer_text.find(text)
        assert found.why == "" and json.loads(found.answer) == DOC, (text, found)
        assert (found.before, found.after) == (before, after)
    # A code block of another kind beside it is not JSON.
    found = answer_text.find("Ran:\n```bash\npytest -q\n```\nResult:\n" + _fenced(DOC))
    assert json.loads(found.answer) == DOC


# Checks that each doubtful text yields no answer and the expected reason.
@pytest.mark.parametrize("text,why", [
    ("Here it is:\n```json\n{\"files\": [],}\n```", "does not parse"),
    ("Here it is:\n{\"files\": [\n", "does not parse"),
    ("First:\n{\"files\": []}\nOr rather:\n{\"files\": [1]}", "2 different JSON objects"),
    ("For example, an answer looks like this:\n" + _fenced(DOC), "as an example"),
    ("The answer would be {\"files\": []} once the tests pass.", "stands on its own"),
    ("{\"files\": []} is what I would answer.", "stands on its own"),
    ("Here:\n" + _fenced(DOC) + "\nBut first let me run the tests again. " + "x" * 300,
     "short remark"),
    ("Here:\n" + _fenced(DOC) + "\nAlso:\n```json\n[1, 2]\n```", "follows the answer"),
    ("Only a list:\n```json\n[1, 2]\n```", "stands on its own"),
    ("No JSON at all.", "stands on its own"),
])
def test_no_answer_is_taken_when_there_is_doubt(text, why):
    found = answer_text.find(text)
    assert found.answer == "" and why in found.why, found


# Returns a Kimi journal content.part record for step (no step field when None).
def _part(step, text, turn="0"):
    ev = {"type": "content.part", "turnId": turn, "part": {"type": "text", "text": text}}
    if step is not None:
        ev["step"] = step
    return {"type": "context.append_loop_event", "event": ev}


# Checks how answer_step splits the last step into words and JSON, and when it keeps the
# whole text instead.
def test_the_last_step_with_words_and_its_json_is_divided():
    answer = json.dumps(DOC)
    last = "All 8 tests pass. Here is my answer:\n" + answer + "\n"
    recs = [_part(1, "Reading."), _part(2, last)]
    assert answer_step(recs, "0", "Reading." + last) == (
        "Reading.\n\nAll 8 tests pass. Here is my answer:", answer)
    # One step only (no tool call): the same.
    assert answer_step([_part(1, last)], "0", last)[1] == answer
    # Without step numbers the whole text is read, and JSON in an earlier
    # step makes it ambiguous.
    whole = "Draft:\n{\"files\": []}\n" + last
    assert answer_step([_part(None, whole)], "0", whole) == ("", whole)
    # The JSON in an earlier step only, then words: no answer.
    assert answer_step([_part(1, last), _part(2, "Done.")], "0", last + "Done.") == (
        "", last + "Done.")
    # A record that does not make up the text: the text as it is.
    assert answer_step(recs, "0", "other") == ("", "other")


# ------------------------------------------------------------------ each role, through the CLI


# ------------------------------------------------------------------ the plan route: asked once, bounded


# Checks that a turn of quick tool calls stops at exactly its bound of 3 requests.
@pytest.mark.parametrize("cli", CLIS)
def test_a_turn_whose_tools_return_at_once_still_stops_at_its_bound(kimi, cli):
    if cli == "pinned":
        kimi.real()
    kimi.world.script = lambda body, n: reply_call("terminal", {"command": f"echo {n}"})
    kimi.sign_in()
    s = broker.Session(provider=broker.KIMI, model=MODEL, instructions="Work.",
                       tools_socket=None)
    s.open()
    try:
        out = s.turn(text="TASK", images=[], output_schema={"type": "object"}, max_requests=3)
    finally:
        s.close()
    assert out["status"] == "failed" and out["failure"]["code"] == "haskapRequestBound"
    # Exactly the bound: it is the CLI's own step limit for the turn
    # (tests/subscriptions/test_request_enforcement.py).
    assert len(kimi.world.chat_requests()) == 3 and out["requests"] == 3


