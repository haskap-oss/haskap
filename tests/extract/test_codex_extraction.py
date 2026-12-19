# tests/extract/test_codex_extraction.py
# Purpose: Codex CLI's extraction through the wire: the spec is built from the pinned
#   source and the captured first requests, which must agree (a capture that does not is
#   refused), and the file is up to date; the pieces the reference executor reproduces
#   exactly (serde_json's argument errors, an unknown field refused, Codex's output
#   truncation, the plan-guidance filter, the -o file a failed turn leaves empty, the
#   history an overflowing compaction trims, the server's Retry-After read and waited for,
#   deciding a server-directed error); the Responses stand-in and the comparable form
#   of traffic; branch arms read
#   from traffic; the executor's turn outside any jail; and, for real, the whole fidelity
#   suite (the original in its jail against the extracted spec, every request compared)
#   with full branch coverage, and a wrong spec caught.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where
#   Codex is not installed (test mode hides the toolchains folder) or bubblewrap cannot
#   start a sandbox.

from __future__ import annotations

import copy
import importlib.util
import json
import shutil
import sys
from collections import Counter

import pytest

from harness.extract import (
    agentspec,
    clone,
    declarations,
    fidelity,
    responses_agent,
    responses_standin,
    wire,
)

CFG = clone.load_config("codex")


def _builder():
    s = importlib.util.spec_from_file_location("hx_codex_build", CFG.builder)
    module = importlib.util.module_from_spec(s)
    s.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def doc():
    return agentspec.load(CFG.spec)


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return toolchains.codex() is not None and _bwrap_works()


def test_the_spec_is_built_from_source_and_wire_and_is_up_to_date(doc):
    built = _builder().build(CFG.entry)
    assert agentspec.validate(built) == []
    assert agentspec.dumps(built) == CFG.spec.read_text(encoding="utf-8")
    meta = doc["metadata"]["haskap"]
    assert meta["provenance"]["licence"] == "Apache-2.0"
    assert meta["provenance"]["notice"].startswith("OpenAI Codex")
    assert meta["provenance"]["modified"] is False
    # Every catalogue model and the fallback have a profile, a prompt and their tools.
    catalogue = declarations.read_codex_models(
        CFG.entry.source_dir / "codex-rs" / "models-manager" / "models.json")
    assert set(meta["profiles"]) == set(catalogue) | {"fallback"}
    kinds = Counter(p["kind"] for p in meta["profiles"].values())
    assert kinds == {"code_mode": 13, "direct": 1, "fallback": 1}
    for p in meta["profiles"].values():
        assert meta["templates"][p["instructions"]]
        # 0.171.0 sends the system prompt as the first developer message of every request,
        # after the tool list in code mode.
        assert p["instructions_placement"] == "developer_message"
        assert p["prefix_items"] == (2 if p["kind"] == "code_mode" else 1)
        for t in p["tools"]:
            assert doc["$referenced_components"][t]["metadata"]["haskap"]["wire_schema"]


def test_a_capture_that_disagrees_with_the_source_is_refused(tmp_path):
    module = _builder()
    shutil.copytree(module.WIRE, tmp_path / "wire")
    rec = json.loads((tmp_path / "wire" / "gpt-5.5.json").read_text(encoding="utf-8"))
    rec["body"]["input"][0]["content"][0]["text"] += "\nAn extra line."
    (tmp_path / "wire" / "gpt-5.5.json").write_text(json.dumps(rec), encoding="utf-8")
    module.WIRE = tmp_path / "wire"
    with pytest.raises(module.SpecBuildError, match="gpt-5.5: the instructions sent"):
        module.build(CFG.entry)


def test_the_plan_guidance_filter():
    text = ("# A\nkeep\n## Planning\nYou have access to an `update_plan` tool.\nmore\n"
            "## Next\n- Use the plan tool to track.\n  indented\n- other\n")
    assert declarations.codex_without_update_plan(text) == "# A\nkeep\n## Next\n- other\n"


@pytest.mark.parametrize("text,message", [
    ('{"cmd": ', "EOF while parsing a value at line 1 column 8"),
    ('{"nocmd": 1}', "missing field `cmd` at line 1 column 12"),
    ('{"cmd": 7}', "invalid type: integer `7`, expected a string at line 1 column 9"),
    ('{"cmd": "x"} y', "trailing characters at line 1 column 14"),
])
def test_arguments_fail_as_serde_json_says(doc, text, message):
    fields = doc["$referenced_components"]["exec_command"]["metadata"]["haskap"][
        "argument_fields"]
    with pytest.raises(responses_agent.ArgsError) as e:
        responses_agent.parse_args(text, fields)
    assert str(e.value) == message


def test_arguments_take_their_defaults(doc):
    fields = doc["$referenced_components"]["write_stdin"]["metadata"]["haskap"][
        "argument_fields"]
    assert responses_agent.parse_args('{"session_id": 5, "x": 1}', fields) == {
        "session_id": 5, "chars": "", "yield_time_ms": 250, "max_output_tokens": None}


def test_a_tool_that_denies_unknown_fields_refuses_them_as_serde_json_says(doc):
    h = doc["$referenced_components"]["send_message_to_user_async"]["metadata"]["haskap"]
    assert h["deny_unknown_fields"] is True and h["implementation"] == "send_message_async"
    with pytest.raises(responses_agent.ArgsError) as e:
        responses_agent.parse_args('{"message": "hi", "urgent": true}', h["argument_fields"],
                                   deny_unknown=True)
    assert str(e.value) == "unknown field `urgent`, expected `message` at line 1 column 26"
    assert responses_agent.parse_args('{"message": "hi", "urgent": true}',
                                      h["argument_fields"]) == {"message": "hi"}


def test_the_last_message_file_and_a_trimmed_history_are_as_codex_leaves_them(doc):
    # codex exec's -o file: the last agent message when the turn completed, empty when it
    # failed.
    assert responses_agent.last_message(doc, "completed", "Done.") == "Done."
    assert responses_agent.last_message(doc, "failed", "partial") == ""
    # An overflowing compaction leaves out the oldest item after the prefix, with its call or
    # output.
    hist = [{"type": "message", "role": "developer"},
            {"type": "function_call", "call_id": "c1"}, {"type": "message", "role": "user"},
            {"type": "function_call_output", "call_id": "c1"}]
    assert responses_agent._without_first(hist, 1) == [hist[0], hist[2]]
    assert responses_agent._without_first(hist, 2) == [hist[0], hist[1], hist[3]]


def test_output_is_cut_in_its_middle_as_codex_cuts_it():
    text = "".join(f"{i}\n" for i in range(1, 30001))
    out = responses_agent.formatted_truncate(text, 10000)
    assert out.startswith("Warning: truncated output (original token count: 42224)\n"
                          "Total output lines: 30000\n\n1\n2\n")
    assert "…32224 tokens truncated…" in out
    assert out.endswith("29999\n30000\n")
    assert responses_agent.formatted_truncate("short\n", 10000) == "short\n"


def test_the_stand_in_answers_with_ids_both_sides_share():
    body = {"input": [{"output": "Process running with session ID 4321\n"},
                      {"output": [{"text": "Script running with cell ID 7\nWall"}]}]}
    r = responses_standin.reply({"say": "hi", "exec": ["ls"],
                                 "calls": [{"name": "write_stdin",
                                            "arguments": {"session_id": "$session"}},
                                           {"name": "wait", "arguments": {"cell_id": "$cell"}}]},
                                3, body)
    assert [i["id"] for i in r.items] == ["msg_3_0", "fc_3_1", "fc_3_2", "fc_3_3"]
    assert json.loads(r.items[2]["arguments"]) == {"session_id": 4321}
    assert json.loads(r.items[3]["arguments"]) == {"cell_id": "7"}
    cut = responses_standin.reply({"say": "x", "fault": "cut"}, 1)
    assert not cut.completed and cut.items
    names = [e for e, _ in responses_standin.events(cut)]
    assert "response.completed" not in names
    assert responses_standin.reply({"status": 429}, 1).status == 429
    model = responses_standin.ScriptedResponses([{"say": "a"}])
    model.request({"input": []})
    assert model.request({"input": []}).status == responses_standin.EXHAUSTED_STATUS


def test_the_servers_retry_after_is_read_as_codex_reads_it(doc):
    rs = responses_standin
    assert rs.retry_after(rs.reply({"status": 429, "headers": {"Retry-After": "3"}}, 1)) == 3.0
    assert rs.retry_after(rs.reply({"status": 503, "headers": {
        "retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"}}, 1)) == 0.0
    assert rs.retry_after(rs.reply({"status": 429, "headers": {"retry-after": "soon"}}, 1)) \
        is None
    assert rs.retry_after(rs.reply({"status": 429}, 1)) is None
    failed = rs.reply({"fail": {"code": "server_is_overloaded",
                                "headers": {"retry-after": "2"}}}, 1)
    assert rs.retry_after(failed) == 2.0
    # The verdict a server-directed error takes: retried with advice, the turn ended without;
    # a usage limit ends it whatever the advice.
    errs = doc["metadata"]["haskap"]["retry"]["errors"]

    def verdict(entry):
        rule = responses_agent.error_rule(errs, rs.reply(entry, 1))
        return rule["then"], rule["kind"]

    ra = {"retry-after": "0"}
    assert verdict({"status": 429}) == ("fatal", "http_429")
    assert verdict({"status": 429, "headers": ra}) == ("retry", "http_429")
    assert verdict({"status": 429, "headers": ra,
                    "error": {"type": "usage_limit_reached"}}) == ("fatal", "http_429")
    assert verdict({"status": 503, "headers": ra, "error": {"code": "server_is_overloaded"}}) \
        == ("retry", "http_503_overloaded")
    assert verdict({"fail": {"code": "server_is_overloaded"}}) == ("fatal", "failed_overloaded")
    assert verdict({"fail": {"code": "server_is_overloaded", "headers": ra}}) == \
        ("retry", "failed_overloaded")
    assert verdict({"status": 400, "headers": ra}) == ("fatal", "http_400")


def test_a_retry_waits_as_long_as_the_server_says(doc, tmp_path):
    waits: list[float] = []
    model = responses_standin.ScriptedResponses([
        {"status": 429, "headers": {"retry-after": "7"}}, {"status": 500}, {"say": "Done."}])
    r = responses_agent.run(doc, model, {"task": "Wait."}, sleep=waits.append,
                            settings={"model": "gpt-5.5", "cwd": str(tmp_path),
                                      "codex_home": str(tmp_path / "home"), "hooks": []})
    assert r.exit_status == "completed" and len(model.requests) == 3
    # The 429's own advice, then the transport's backoff for the 500.
    assert waits == [7.0, 0.2]


def test_the_comparable_form_of_traffic():
    def req(cwd, sid, chunk):
        return {"body": {"prompt_cache_key": "abc", "client_metadata": {"x": 1}, "input": [
            {"type": "message", "id": "msg_01a1d954-a147-7bd2-a63c-0f9f4d9632f7",
             "content": [{"text": f"<cwd>{cwd}</cwd>"}]},
            {"type": "function_call_output", "id": "fco_01a1d954-a147-7bd2-a63c-0f9f4d9632f8",
             "output": f"Chunk ID: {chunk}\nWall time: 0.2513 seconds\n"
                       f"Process running with session ID {sid}\n"},
            {"type": "function_call", "arguments": f'{{"session_id": {sid}}}'}]},
            "headers": {"originator": "codex_exec", "x-client-request-id": "r"}}

    a = wire.normalize([req("/tmp/a/ws", 8570, "aaaaaa")], {"/tmp/a/ws": "<cwd>"})
    b = wire.normalize([req("/tmp/b/ws", 1234, "bbbbbb")], {"/tmp/b/ws": "<cwd>"})
    assert a == b
    assert a[0]["headers"] == {"originator": "codex_exec"}
    assert "client_metadata" not in a[0]["body"]
    assert a[0]["body"]["input"][1]["output"] == (
        "Chunk ID: <chunk>\nWall time: <t> seconds\nProcess running with session ID <s1>\n")


def test_branch_arms_are_read_from_traffic(doc):
    meta = doc["metadata"]["haskap"]
    first = {"input": [{"type": "message", "role": "user"}],
             "tools": [{"name": "exec_command"}, {"name": "apply_patch"}]}
    call = responses_standin.reply({"exec": ["echo hi"]}, 2)
    after = {**first, "input": [*first["input"], dict(call.items[0]),
                                {"type": "function_call_output", "call_id": "call_2_0",
                                 "output": "Chunk ID: abcdef\nWall time: 0.0000 seconds\n"
                                           "Process exited with code 0\nOriginal token count: "
                                           "1\nOutput:\nhi\n"}]}
    requests = [{"body": first, "reply": responses_standin.Reply(status=500)},
                {"body": first, "reply": call},
                {"body": after, "reply": responses_standin.reply({"say": "done"}, 3)}]
    arms = wire.arms_from_traffic(doc, requests, 0)
    assert arms == Counter({
        ("model.profile", "direct"): 1, ("model.reply", "retry:http_5xx"): 1,
        ("model.reply", "completed"): 2, ("tool.dispatch", "unified_exec"): 1,
        ("tool.arguments", "valid"): 1, ("hook.pre_tool_use", "allowed"): 1,
        ("exec.result", "exited_zero"): 1, ("exec.output", "whole"): 1,
        ("turn.next", "tool_calls"): 1, ("context.check", "below_limit"): 1,
        ("turn.next", "final"): 1, ("turn.end", "completed"): 1})
    assert wire.reply_class(doc, responses_standin.Reply(status=400)) == ("http_400", "fatal")
    assert set(meta["retry"]["errors"]) >= {"http", "failed", "incomplete", "closed_early"}


def test_what_is_different_on_windows_is_put_in_there_alone(doc):
    there = agentspec.for_system(doc, "win32")
    assert agentspec.for_system(doc, "linux") is doc and agentspec.validate(there) == []
    settings = there["metadata"]["haskap"]["settings"]
    assert settings["shell_name"]["default"] == "powershell"
    assert "pretooluse_hook.py" in json.dumps(settings["hooks"]["default"])
    run = there["$referenced_components"]["exec_command"]["metadata"]["haskap"]["wire_schema"]
    assert "10000-30000 ms" in json.dumps(run)
    assert "<shell>powershell</shell>" in json.dumps(there["metadata"]["haskap"]["contexts"])
    assert "<shell>bash</shell>" not in json.dumps(there["metadata"]["haskap"]["contexts"])
    # The document itself is as it was.
    assert doc["metadata"]["haskap"]["settings"]["shell_name"]["default"] == "bash"


def test_the_differences_of_two_documents_make_the_second_of_the_first():
    one = {"a": {"b": [1, {"c": 2}], "gone": 1}, "d": [1, 2], "e": 1, "same": None}
    two = {"a": {"b": [1, {"c": 3}], "new": {"x": []}}, "d": [1], "e": True, "same": None}
    found = agentspec.differences(one, two)
    assert {"at": ["a", "b", 1, "c"], "value": 3} in found and {"at": ["a", "gone"]} in found
    whole = {**one, "metadata": {"haskap": {"windows": found}}}
    got = agentspec.for_system(whole, "win32")
    del got["metadata"]
    assert got == two and got["e"] is True


def test_each_shell_is_given_a_command_as_codex_gives_it():
    argv = responses_agent.shell_argv
    assert argv("/bin/bash", "ls", True) == ["/bin/bash", "-lc", "ls"]
    assert argv("/bin/sh", "ls", False) == ["/bin/sh", "-c", "ls"]
    assert argv(r"C:\Windows\cmd.exe", "dir", False) == [r"C:\Windows\cmd.exe", "/c", "dir"]
    said = responses_agent.UTF8_OUTPUT + "ls"
    assert argv(r"C:\x\PowerShell.EXE", "ls", False) == [
        r"C:\x\PowerShell.EXE", "-NoProfile", "-Command", said]
    assert argv("pwsh", said, True) == ["pwsh", "-Command", said]


def test_the_extracted_turn_outside_a_jail(doc, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    model = responses_standin.ScriptedResponses([
        {"status": 500},
        {"exec": ['[IO.File]::WriteAllText("$PWD\\x.txt", "x`n"); "made"'
                  if sys.platform == "win32" else "printf 'x\\n' > x.txt; echo made"]},
        {"calls": [{"name": "nosuch", "arguments": {}}]}, {"say": "Done."}])
    r = responses_agent.run(doc, model, {"task": "Make x."}, sleep=lambda _s: None,
                            settings={"model": "gpt-5.5", "cwd": str(ws),
                                      "codex_home": str(tmp_path / "home"), "hooks": []})
    assert r.exit_status == "completed" and r.submission == "Done."
    assert (ws / "x.txt").read_text(encoding="utf-8") == "x\n"
    bodies = [q["body"] for q in model.requests]
    assert len(bodies) == 4 and bodies[0] == {**bodies[1], "prompt_cache_key":
                                              bodies[0]["prompt_cache_key"]}
    assert "instructions" not in bodies[0]
    assert bodies[0]["input"][0]["role"] == "developer"
    assert bodies[0]["input"][0]["content"][0]["text"] == doc["metadata"]["haskap"][
        "templates"]["instructions.gpt-5.5"]
    assert bodies[0]["input"][-1]["content"][0]["text"] == "Make x."
    out = bodies[2]["input"][-1]["output"].replace("\r\n", "\n")
    assert out.startswith("Chunk ID: ") and out.endswith(
        "Process exited with code 0\nOriginal token count: 2\nOutput:\nmade\n")
    assert bodies[3]["input"][-1]["output"] == "unsupported call: nosuch"
    assert r.decisions[("model.reply", "retry:http_5xx")] == 1
    assert r.decisions[("turn.next", "final")] == 1


def _no_sleep(_s: float) -> None:
    return None


@pytest.mark.slow
@pytest.mark.skipif(not _ready(), reason="Codex is not installed here, or no sandbox")
def test_the_whole_suite_agrees_with_full_branch_coverage(tmp_path):
    report = fidelity.run_wire_suite(CFG, tmp_path, sleep=_no_sleep)
    failing = {c.case: c.problems for c in report.cases if not c.ok}
    assert failing == {}
    assert report.coverage.missing == []
    assert report.coverage.forbidden == []
    assert report.coverage.undeclared == []
    assert report.taken == report.reachable
    assert clone.upstream_untouched(CFG) == ""


@pytest.mark.slow
@pytest.mark.skipif(not _ready(), reason="Codex is not installed here, or no sandbox")
def test_a_wrong_spec_is_caught(tmp_path, doc):
    bad = copy.deepcopy(doc)
    meta = bad["metadata"]["haskap"]
    meta["dispatch"]["hook_blocked"] = "Blocked by a hook: {reason}. Command: {command}"
    meta["retry"]["stream"]["max_retries"] = 4
    report = fidelity.run_wire_suite(CFG, tmp_path, doc=bad, sleep=_no_sleep,
                                     only=["hook-blocks", "status-exhausted"])
    problems = {c.case: " ".join(c.problems) for c in report.cases}
    assert "request 2 differs at .body.input[5].output" in problems["hook-blocks"]
    assert "5 model requests != 6" in problems["status-exhausted"]
    assert not report.ok
