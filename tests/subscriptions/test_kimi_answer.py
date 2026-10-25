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

from harness.agents import schemas as S
from harness.models import Role
from harness.subscription import answer_text, broker, plan_role, schema
from harness.subscription.kimi_runtime import answer_step
from tests.support import chain_world as cw
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call, reply_text

MODEL = "kimi-code/kimi-for-coding"
CLIS = ["standin", pytest.param("pinned", marks=[pytest.mark.toolchain, needs_real_cli()])]
DOC = {"files": [{"path": "README.md", "change": "updated", "reason": "the slug"}],
       "statements": [], "checks": [], "unchanged_because": None, "uncertainties": [],
       "outside_docs": []}
ROLES = [
    pytest.param(Role.BUILDER, S.BuilderOut,
                 {"message": "done", "implemented": True, "no_change_needed": False,
                  "what_changed": "added --tag", "test_added": "tests/test_tag.py"}, id="builder"),
    pytest.param(Role.SECURITY_REVIEWER, S.VerdictOut,
                 {"verdict": "pass", "reasoning": "no defect in the change"}, id="reviewer"),
    pytest.param(Role.RND_COMPARE, S.CompareOut,
                 {"approaches": [{"id": "A1", "overview": "one", "tradeoffs": "t", "risks": "r"}]},
                 id="research"),
    pytest.param(Role.TEST_ENGINEER, S.AcceptanceTestsOut,
                 {"message": "done", "tests": [], "untestable": []}, id="test_engineer"),
    pytest.param(Role.DOCUMENTATION, S.DocumentationOut, DOC, id="documentation"),
    pytest.param(Role.HELPER, S.HelperOut, {"message": "done", "report": "found it"}, id="helper"),
]


# Expands parameter cases to run each on the stand-in CLI, and those whose id is in
# pinned also on the pinned CLI (marked toolchain).
# Returns: A list of pytest.param values with cli first.
def on_clis(params, pinned: set[str]) -> list:
    out = []
    for p in params:
        values, pid, marks = (p.values, p.id, list(p.marks)) if hasattr(p, "values") else ((p,), p, [])
        out.append(pytest.param("standin", *values, id=f"standin-{pid}", marks=marks))
        if pid in pinned:
            out.append(pytest.param("pinned", *values, id=f"pinned-{pid}",
                                    marks=[*marks, pytest.mark.toolchain, needs_real_cli()]))
    return out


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

# Checks for each role that a last step of words and fenced JSON is the role's answer
# from two requests, with the words kept as a message before it.
@pytest.mark.parametrize("cli,role,schema_cls,answer", on_clis(ROLES, {"documentation"}))
def test_each_roles_answer_in_a_step_with_words_is_taken_without_asking_again(
        kimi, cli, role, schema_cls, answer):
    if cli == "pinned":
        kimi.real()
    said = "All checks pass. Here is my answer:"
    steps = [{**reply_call("terminal", {"command": "echo checked"}), "text": "Let me check."},
             reply_text(said + "\n\n" + _fenced(answer) + "\n")]
    kimi.world.script = lambda body, n: steps[min(sum(
        m["role"] == "tool" for m in body["messages"]), len(steps) - 1)]
    kimi.sign_in()
    s = broker.Session(provider=broker.KIMI, model=MODEL, instructions=f"Act as {role.value}.",
                       tools_socket=None)
    items: list = []
    s.on_item = items.append
    s.open()
    try:
        out = s.turn(text="TASK", images=[], output_schema=schema.strict(schema_cls))
    finally:
        s.close()
    assert out["status"] == "completed"
    got = schema.parse(schema_cls, out["text"])
    assert got is not None and json.loads(out["text"]) == answer
    words = [i["text"] for i in items if i["type"] == "agentMessage"]
    assert words[-2:] == ["Let me check.\n\n" + said, out["text"]]
    assert out["collection"]["answer_from_last_step"] is True
    assert len(kimi.world.chat_requests()) == 2


# ------------------------------------------------------------------ the plan route: asked once, bounded

# Builds a chain world whose profile runs on Kimi Code through the current Kimi route.
# Returns: The ChainWorld.
def _world(tmp_path, config, monkeypatch, profile):
    from harness.subscription import kimi_signin

    w = cw.ChainWorld(tmp_path / "run", config, cw.definition(
        {profile: cw.agent(profile, cw.entry("kimi-code", MODEL))}, allowance=True), monkeypatch)
    w.billing.kimi_via = kimi_signin.via()
    return w


# Returns the world's single plan_call event.
def _record(w) -> dict:
    [call] = w.events("plan_call")
    return call


BUILT = {"message": "done", "implemented": True, "no_change_needed": False,
         "what_changed": "added --tag", "test_added": "tests/test_tag.py"}
FIRST = {
    "narrated": "Tests pass. My answer:\n" + _fenced(BUILT),
    "missing": "Tests pass. My answer:\n" + _fenced({"implemented": True}),
    "malformed": "Tests pass. My answer:\n```json\n{\"implemented\": true,\n```",
    "two": "Either\n" + json.dumps(BUILT) + "\nor\n" + json.dumps({**BUILT, "message": "x"}),
    "example": "An example of the format:\n" + _fenced(BUILT),
}


# Checks on the builder's plan route that a clear answer with words is taken at once,
# other cases are asked once for the answer only (counted), and a reply that keeps
# working is stopped as at its bound with the reason.
@pytest.mark.parametrize("cli,case", on_clis([*FIRST, "keeps_working"], {"narrated", "keeps_working"}))
def test_on_the_plan_route_an_unclear_answer_is_asked_for_once_in_one_request(
        kimi, cli, case, tmp_path, config, monkeypatch):
    if cli == "pinned":
        kimi.real()
    asked: list[str] = []

    # Stand-in Kimi reply: the case's first text to the task; to the answer-only prompt,
    # a tool call when the case keeps working, otherwise the answer.
    def script(body, n):
        users = [m for m in body["messages"] if m["role"] == "user"]
        last = users[-1]["content"] if users else ""
        last = last if isinstance(last, str) else json.dumps(last)
        asked.append("answer_only" if plan_role.ANSWER_ONLY in last else "task")
        if plan_role.ANSWER_ONLY not in last:
            return reply_text(FIRST.get(case, FIRST["missing"]))
        if case == "keeps_working":
            return reply_call("terminal", {"command": "echo still working"})
        return reply_text(json.dumps(BUILT))

    kimi.world.script = script
    kimi.sign_in()
    w = _world(tmp_path, config, monkeypatch, "builder")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("# notes\n")
    try:
        out, _ = w.call("builder", role=Role.BUILDER, schema=S.BuilderOut, message="Build it.",
                        stage="build", workspace=ws)
    except Exception as exc:          # noqa: BLE001 - what the call ended on is the subject
        out = exc
    rec = _record(w)
    if case == "narrated":
        assert asked == ["task"], asked
        assert isinstance(out, S.BuilderOut) and out.what_changed == "added --tag"
        assert rec["outcome"] == "ok" and rec["requests"] == 1
        return
    if case == "keeps_working":
        # One request for the answer: the turn is stopped as soon as that
        # request asks for a tool, never run on to the call's bound of 40.
        # The CLI may have sent its next request before it takes the stop
        # (that request is interrupted, and counted). The call ends without
        # an answer.
        assert asked[0] == "task" and 1 <= asked.count("answer_only") <= 2, asked
        # Stopped as at its bound (a person may give it more), saying why.
        assert isinstance(out, plan_role.RequestBoundReached), out
        assert "asked for its answer only, it went on working" in out.failure.detail
        assert rec["outcome"] != "ok" and len(asked) <= rec["requests"] <= 3, (rec, asked)
        return
    assert asked[0] == "task" and asked.count("answer_only") == 1, asked
    assert isinstance(out, S.BuilderOut) and out.what_changed == "added --tag", out
    assert asked == ["task", "answer_only"]
    assert rec["outcome"] == "ok" and rec["requests"] == 2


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


# Checks the answer-only turn's request count per provider: 1, or 2 where the answer is
# a tool call (Claude Code, the GLM Coding Plan).
def test_the_answer_only_turn_is_one_request_or_two_where_the_answer_is_a_tool_call():
    assert plan_role.answer_only_requests(broker.KIMI) == 1
    assert plan_role.answer_only_requests("openai") == 1
    assert plan_role.answer_only_requests("claude-code") == 2
    assert plan_role.answer_only_requests("glm-coding") == 2
