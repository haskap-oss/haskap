# tests/extract/test_executor.py
# Purpose: The reference executor running mini-swe-agent's extracted spec against the
#   in-process scripted model, outside any jail (its commands are harmless and fixed): the
#   messages it produces turn by turn (the submitting command's own observation is "not
#   executed", as upstream), each format error's exact text, the format-error, step, cost
#   and wall-time limits, a command timeout, the model retry policy (the client's own
#   retries, then the agent's waits) and an abort. The comparison with the real entry is
#   tests/extract/test_fidelity.py.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.extract import agentspec, executor, standin
from harness.extract.clone import load_config

MODEL = "openai/gpt-4.1-mini"
PRICES = {"gpt-4.1-mini": {"input": 0.4, "output": 1.6}}


@pytest.fixture(scope="module")
def doc():
    return agentspec.load(load_config("mini-swe-agent").spec)


def _run(doc, tmp_path, script, *, settings=None, sleeps=None, task="Do it."):
    tmp_path.mkdir(parents=True, exist_ok=True)
    model = standin.ScriptedModel(script, MODEL, PRICES)
    kw = {"sleep": sleeps.append} if sleeps is not None else {}
    r = executor.run(doc, model, {"task": task}, tmp_path, settings=settings, **kw)
    return r, model


def test_a_turn_that_submits_midway(doc, tmp_path):
    r, model = _run(doc, tmp_path, [{"bash": [
        "echo one", "printf 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\\nmy change\\n'",
        "echo three > three.txt"]}], task="Fix the bug.")
    assert (r.exit_status, r.submission, r.outcome) == ("Submitted", "my change\n", "completed")
    roles = [m["role"] for m in r.messages]
    assert roles == ["system", "user", "assistant", "tool", "tool", "tool", "exit"]
    assert r.messages[1]["content"].startswith("Please solve this issue: Fix the bug.")
    first, second, third = (json.loads(m["content"]) for m in r.messages[3:6])
    assert first == {"returncode": 0, "output": "one\n"}
    assert second == third == {"returncode": -1, "output": "",
                               "exception_info": "action was not executed"}
    assert [m["tool_call_id"] for m in r.messages[3:6]] == ["call_1_0", "call_1_1", "call_1_2"]
    assert not (tmp_path / "three.txt").exists()
    assert r.messages[-1] == {"role": "exit", "content": "my change\n",
                              "extra": {"exit_status": "Submitted", "submission": "my change\n"}}
    assert r.decisions[("observation.padding", "padded")] == 1
    assert r.decisions[("env.finished", "submitted")] == 1
    assert len(model.requests) == 1
    assert model.requests[0]["tools"] == [
        doc["$referenced_components"]["bash"]["metadata"]["haskap"]["wire_schema"]]


def test_each_format_error_and_the_count_reset(doc, tmp_path):
    r, _ = _run(doc, tmp_path, [
        {"say": "talk only"},
        {"calls": [{"name": "python", "arguments": {"command": "ls"}}]},
        {"bash": ["echo ok"]},
        {"calls": [{"name": "bash", "arguments": '{"command": '}]},
        {"calls": [{"name": "bash", "arguments": {"cmd": "ls"}}]},
        {"bash": ["echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"]}])
    assert r.exit_status == "Submitted"
    errors = [m["content"] for m in r.messages if m.get("extra", {}).get("interrupt_type")]
    assert len(errors) == 4
    assert all(e.startswith("Tool call error:") for e in errors)
    assert "No tool calls found in the response." in errors[0]
    assert "<error>\nUnknown tool 'python'.\n</error>" in errors[1]
    assert ("<error>\nError parsing tool call arguments: Expecting value: line 1 column 13 "
            "(char 12).Missing 'command' argument in bash tool call.\n</error>") in errors[2]
    assert "<error>\nMissing 'command' argument in bash tool call.\n</error>" in errors[3]
    # A malformed turn's assistant message is not kept.
    assert [m["role"] for m in r.messages].count("assistant") == 2
    assert r.decisions[("agent.format_errors", "below_limit")] == 4
    assert r.decisions[("agent.step", "clean")] == 1


def test_truncation_and_repeated_format_errors(doc, tmp_path):
    r, model = _run(doc, tmp_path, [{"say": "a", "finish_reason": "length"},
                                    {"say": "b", "finish_reason": "tool_calls"},
                                    {"say": "c"}])
    assert r.exit_status == "RepeatedFormatError" and r.outcome == "completed"
    errors = [m["content"] for m in r.messages if m["role"] == "user"][1:]
    assert errors[0].startswith("Your previous response reached the output token limit "
                                "(finish_reason=length)")
    assert "(finish_reason=tool_calls)" in errors[1]
    assert errors[2].startswith("Tool call error:")
    assert len(model.requests) == 3
    assert r.messages[-1]["content"] == "RepeatedFormatError"


def test_step_and_cost_limits(doc, tmp_path):
    r, model = _run(doc, tmp_path / "a", [{"bash": ["echo a"]}, {"bash": ["echo b"]},
                                          {"bash": ["echo c"]}], settings={"step_limit": 2})
    assert (r.exit_status, len(model.requests)) == ("LimitsExceeded", 2)
    assert r.decisions[("agent.limits", "step_limit")] == 1
    r, model = _run(doc, tmp_path / "b", [
        {"bash": ["echo a"], "usage": {"prompt_tokens": 1_000_000}}, {"bash": ["echo b"]}],
        settings={"cost_limit": 0.3})
    assert (r.exit_status, len(model.requests)) == ("LimitsExceeded", 1)
    assert r.decisions[("model.cost", "priced")] == 1
    assert r.messages[2]["extra"]["cost"] == pytest.approx(0.4)


def test_wall_time_and_a_command_timeout(doc, tmp_path):
    r, model = _run(doc, tmp_path / "a", [{"bash": ["sleep 1.2"]}, {"bash": ["echo never"]}],
                    settings={"wall_time_limit_seconds": 1})
    assert (r.exit_status, len(model.requests)) == ("TimeExceeded", 1)
    r, _ = _run(doc, tmp_path / "b", [{"bash": ["sleep 5"]},
                                      {"bash": ["echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"]}],
                settings={"timeout": 1})
    seen = json.loads(r.messages[3]["content"])
    assert seen == {"returncode": -1, "output": "", "exception_info":
                    "An error occurred while executing the command: Command 'sleep 5' timed "
                    "out after 1 seconds"}
    assert r.decisions[("env.execute", "exception")] == 1


def test_model_retries_then_gives_up_or_aborts(doc, tmp_path):
    sleeps: list[float] = []
    ok = [{"bash": ["echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"]}]
    r, model = _run(doc, tmp_path / "a", [{"status": 500}] * 3 + ok, sleeps=sleeps)
    assert r.exit_status == "Submitted"
    assert len(model.requests) == 4  # the client's own two retries, then the agent's
    assert sleeps == [4]
    assert r.decisions[("model.retry", "retry")] == 1
    sleeps.clear()
    r, model = _run(doc, tmp_path / "b", [{"status": 503}] * 30, sleeps=sleeps)
    assert (r.exit_status, r.outcome) == ("ServiceUnavailableError", "failed")
    assert len(model.requests) == 30
    assert sleeps == [4, 4, 4, 8, 16, 32, 60, 60, 60]
    r, model = _run(doc, tmp_path / "c", [{"status": 404}])
    assert (r.exit_status, r.outcome, len(model.requests)) == ("NotFoundError", "failed", 1)
    assert r.decisions[("agent.step", "uncaught")] == 1
    assert r.messages[-1]["extra"] == {"exit_status": "NotFoundError", "submission": ""}


def test_what_the_executor_refuses(doc, tmp_path):
    model = standin.ScriptedModel([], MODEL)
    with pytest.raises(executor.SpecError, match="no such settings"):
        executor.Executor(doc, model, settings={"steps": 1})
    with pytest.raises(executor.SpecError, match="missing inputs"):
        executor.Executor(doc, model).run({})
    bad = json.loads(json.dumps(doc))
    bad["control_flow_connections"].pop()
    with pytest.raises(executor.SpecError, match="not valid"):
        executor.Executor(bad, model)


def test_the_stand_ins_answer_a_bad_length_or_deep_json_instead_of_dropping_the_request():
    import http.client

    from harness.extract import responses_standin

    deep = b"[" * 100000 + b"]" * 100000
    with standin.StandIn([], MODEL) as chat, responses_standin.ResponsesStandIn([]) as resp:
        for port, path, body in ((chat.port, "/v1/chat/completions", b"{}"),
                                 (resp.port, "/v1/responses", deep)):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            conn.putrequest("POST", path)
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", "abc" if body == b"{}" else str(len(body)))
            conn.endheaders()
            if body != b"{}":
                conn.send(body)
            reply = conn.getresponse()
            reply.read()
            assert reply.status >= 200
            conn.close()
