# tests/entries/test_rehost.py
# Purpose: Checks re-hosting (harness.entries.rehost): an entry's requests answered by a plan
#   session that is offered the entry's own tools over MCP (harness.entries.rehost_tools).
#   A call the plan's model makes goes back to the entry as its protocol's tool call, and
#   the entry's next request answers the waiting call so the same turn goes on; the
#   conversation is continued, never re-sent; a rewritten history starts again with a
#   transcript; a plan limit is a 429; requests are read and answered in Chat Completions,
#   Messages and the Responses API (freeform tools kept freeform, a namespace's tools named
#   whole and called back in their namespace), whole or streamed; and
#   end to end through a real Proxy, a re-hosted grant is answered by its conversation,
#   counted as plan usage, and its session ends when the grant is revoked.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py.

from __future__ import annotations

import json
import urllib.request
from types import SimpleNamespace

import pytest

from adapters._shared.injail import unix_client
from harness.entries import rehost
from harness.runtime import proxy

BASH = {"type": "function", "function": {"name": "bash", "description": "Run a command",
                                         "parameters": {"type": "object"}}}
SYSTEM = {"role": "system", "content": "You are an agent. Use the bash tool."}
TASK = {"role": "user", "content": "Make hello.txt"}


# A plan session that follows a script: ("call", name, arguments) calls a tool over the
# conversation's MCP socket and waits for its result, as the runtimes do; ("text", s) ends
# the turn with s; ("fail", kind) ends it failed.
class FakeSession:
    def __init__(self, script, tools_socket):
        self.script = list(script)
        self.tools_socket = tools_socket
        self.turns: list[str] = []
        self.results: list[dict] = []
        self.closed = False

    def _mcp(self, msg: dict) -> dict:
        with unix_client.connect(str(self.tools_socket)) as c:
            f = c.makefile("rwb")
            f.write(json.dumps(msg).encode() + b"\n")
            f.flush()
            return json.loads(f.readline())

    def turn(self, **kw):
        self.turns.append(kw["text"])
        while self.script:
            step = self.script.pop(0)
            if step[0] == "call":
                r = self._mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": step[1], "arguments": step[2]}})
                self.results.append(r["result"])
            elif step[0] == "fail":
                return {"status": "failed", "failure": {"kind": step[1], "detail": "limit"}}
            elif step[0] == "fail_detail":
                return {"status": "failed", "failure": {"kind": "other", "detail": step[1]}}
            else:
                return {"status": "completed", "text": step[1],
                        "usage": {"inputTokens": 10, "outputTokens": 3}}
        return {"status": "completed", "text": "", "usage": {}}

    def listing(self):
        return self._mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]

    def close(self):
        self.closed = True


def _conv(*script, connection="claude_sub"):
    made: list[tuple[dict, FakeSession]] = []

    def opener(**kw):
        s = FakeSession(script, kw["tools_socket"])
        made.append((kw, s))
        return s, {}

    return rehost.Conversation(connection, "claude-haiku-5-5", open_session=opener), made


def _doc(*messages, tools=(BASH,), stream=False):
    return {"model": "claude-haiku-5-5", "messages": list(messages), "tools": list(tools),
            **({"stream": True} if stream else {})}


def _req(*messages, tools=(BASH,), stream=False):
    return rehost.parse(rehost.CHAT, _doc(*messages, tools=tools, stream=stream))


def _ask(conv, req):
    return rehost.encode(req, conv.answer(req))[0]


def test_the_plan_sees_the_entrys_own_tools_and_its_prompt_as_is():
    conv, made = _conv(("text", "hi"))
    conv.answer(_req(SYSTEM, TASK))
    kw, s = made[0]
    assert kw["instructions"] == "You are an agent. Use the bash tool."
    assert kw["provider"] == "claude-code"
    assert [t["name"] for t in s.listing()["tools"]] == ["bash"]


def test_a_call_goes_to_the_entry_and_its_result_continues_the_same_turn():
    conv, made = _conv(("call", "bash", {"command": "touch hello.txt"}), ("text", "done"))
    first = _ask(conv, _req(SYSTEM, TASK))
    msg = first["choices"][0]["message"]
    assert first["choices"][0]["finish_reason"] == "tool_calls"
    call = msg["tool_calls"][0]
    assert call["function"]["name"] == "bash"
    assert json.loads(call["function"]["arguments"]) == {"command": "touch hello.txt"}
    result = {"role": "tool", "tool_call_id": call["id"], "content": "(no output)"}
    second = _ask(conv, _req(SYSTEM, TASK, msg, result))
    assert second["choices"][0]["message"]["content"] == "done"
    s = made[0][1]
    assert len(made) == 1 and len(s.turns) == 1          # one session, one turn
    assert s.results[0]["content"][0]["text"] == "(no output)"
    assert second["usage"]["prompt_tokens"] == 10


def test_a_new_message_after_a_finished_turn_starts_the_next_turn():
    conv, made = _conv(("text", "first"), ("text", "second"))
    first = _ask(conv, _req(SYSTEM, TASK))
    nxt = {"role": "user", "content": "And now?"}
    _ask(conv, _req(SYSTEM, TASK, first["choices"][0]["message"], nxt))
    s = made[0][1]
    assert len(made) == 1 and s.turns == ["Make hello.txt", "And now?"]


# mini-swe-agent leaves a reply that called no tool out of its history and says so in its place: the
# same session goes on. Started again instead, the model knew only a transcript, looked at everything
# anew and said it was done again, 120 times over (seen live).
def test_a_plain_reply_left_out_of_the_history_goes_on_in_the_same_session():
    conv, made = _conv(("call", "bash", {"command": "ls"}), ("text", "All done."),
                       ("call", "bash", {"command": "echo SUBMIT"}), ("text", "x"))
    msg = _ask(conv, _req(SYSTEM, TASK))["choices"][0]["message"]
    result = {"role": "tool", "tool_call_id": msg["tool_calls"][0]["id"], "content": "a.py"}
    assert _ask(conv, _req(SYSTEM, TASK, msg, result))["choices"][0]["message"]["content"] == "All done."
    wrong = {"role": "user", "content": "No tool calls found. To end, run: echo SUBMIT"}
    again = _ask(conv, _req(SYSTEM, TASK, msg, result, wrong))["choices"][0]["message"]
    assert json.loads(again["tool_calls"][0]["function"]["arguments"]) == {"command": "echo SUBMIT"}
    assert len(made) == 1 and made[0][1].turns == ["Make hello.txt", wrong["content"]]
    # Its next request goes on from there as well.
    done = {"role": "tool", "tool_call_id": again["tool_calls"][0]["id"], "content": ""}
    _ask(conv, _req(SYSTEM, TASK, msg, result, wrong, again, done))
    assert len(made) == 1
    # The same request sent again (a client's retry) is no message in its place: it starts anew.
    conv, made = _conv(("text", "a"), ("text", "b"))
    conv.answer(_req(SYSTEM, TASK))
    conv.answer(_req(SYSTEM, TASK))
    assert len(made) == 2


def test_a_rewritten_history_starts_a_new_session_with_a_transcript():
    conv, made = _conv(("text", "a"), ("text", "b"))
    conv.answer(_req(SYSTEM, TASK))
    other = {"role": "assistant", "content": "something I never said"}
    conv.answer(_req(SYSTEM, TASK, other, {"role": "user", "content": "go on"}))
    assert len(made) == 2 and made[0][1].closed
    assert "[Your earlier reply]" in made[1][1].turns[0]


def test_a_plan_limit_is_a_429_and_ends_the_session():
    conv, made = _conv(("fail", "rate_limited"))
    with pytest.raises(rehost.RehostError) as exc:
        conv.answer(_req(SYSTEM, TASK))
    assert exc.value.status == 429 and made[0][1].closed


def test_closing_answers_a_waiting_call_as_not_carried_out():
    conv, made = _conv(("call", "bash", {"command": "sleep 1"}), ("text", "x"))
    conv.answer(_req(SYSTEM, TASK))
    conv.close()
    s = made[0][1]
    for _ in range(50):
        if s.results:
            break
        import time
        time.sleep(0.02)
    assert s.results and s.results[0]["isError"]


def test_a_streamed_chat_answer_is_server_sent_events():
    conv, _ = _conv(("call", "bash", {}))
    req = _req(SYSTEM, TASK, stream=True)
    _answer, out, kind = rehost.encode(req, conv.answer(req))
    conv.close()
    events = out.decode().split("\n\n")
    first = json.loads(events[0].removeprefix("data: "))
    assert kind == "text/event-stream"
    assert first["choices"][0]["delta"]["tool_calls"][0]["index"] == 0
    assert events[-2] == "data: [DONE]"


def test_messages_requests_are_read_and_answered_as_messages():
    doc = {"model": "gpt-6-luna", "system": [{"type": "text", "text": "You are Claude Code."}],
           "stream": True,
           "tools": [{"name": "Bash", "description": "Run", "input_schema": {"type": "object"}},
                     {"type": "web_search_20250305", "name": "web_search"}],
           "messages": [{"role": "user", "content": [{"type": "text", "text": "Make a file"}]}]}
    req = rehost.parse(rehost.MESSAGES, doc)
    assert req.system == "You are Claude Code." and [t.name for t in req.tools] == ["Bash"]
    conv, _ = _conv(("call", "Bash", {"command": "touch a"}), ("text", "ok"),
                    connection="chatgpt_sub")
    answer, out, _kind = rehost.encode(req, conv.answer(req))
    assert answer["stop_reason"] == "tool_use"
    use = answer["content"][0]
    assert use["type"] == "tool_use" and use["input"] == {"command": "touch a"}
    assert use["id"].startswith("toolu_")
    assert b"event: message_start" in out and b"input_json_delta" in out
    follow = rehost.parse(rehost.MESSAGES, {**doc, "messages": doc["messages"] + [
        {"role": "assistant", "content": answer["content"]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": use["id"],
                                      "content": "done"}]}]})
    final, _, _ = rehost.encode(follow, conv.answer(follow))
    assert final["content"] == [{"type": "text", "text": "ok"}]


def test_responses_requests_keep_freeform_tools_freeform():
    doc = {"model": "claude-haiku-5-5", "instructions": "You are Codex.", "stream": True,
           "input": [{"type": "message", "role": "user",
                      "content": [{"type": "input_text", "text": "Patch it"}]}],
           "tools": [{"type": "function", "name": "exec_command", "parameters": {}},
                     {"type": "custom", "name": "apply_patch", "description": "Patch",
                      "format": {"type": "grammar", "definition": "start: ..."}}]}
    req = rehost.parse(rehost.RESPONSES, doc)
    conv, made = _conv(("call", "apply_patch", {"input": "*** Begin Patch"}), ("text", "x"))
    answer, out, _kind = rehost.encode(req, conv.answer(req))
    listed = {t["name"]: t for t in made[0][1].listing()["tools"]}
    conv.close()
    # A freeform tool takes its raw text as ``input``, its grammar in the description.
    schema = listed["apply_patch"]["inputSchema"]
    assert schema["required"] == ["input"] and "start: ..." in str(schema)
    item = answer["output"][0]
    assert item["type"] == "custom_tool_call" and item["input"] == "*** Begin Patch"
    assert b"response.output_item.done" in out and b"response.completed" in out


def test_responses_tools_in_a_namespace_are_named_whole_and_called_back_in_it():
    # Codex gives an MCP server's tools in a namespace ("mcp__<server>"), in ``tools`` or, for
    # its lighter requests, in an ``additional_tools`` item with its own functions in the
    # default namespace; an earlier call names its namespace.
    ns = {"type": "namespace", "name": "mcp__haskap", "description": "",
          "tools": [{"type": "function", "name": "note", "parameters": {"type": "object"}}]}
    doc = {"model": "m", "input": [
        {"type": "additional_tools", "role": "developer", "tools": [
            {"type": "namespace", "name": "functions", "tools": [
                {"type": "function", "name": "read_mcp_resource", "parameters": {}}]}]},
        {"type": "message", "role": "user", "content": "Plan it"},
        {"type": "function_call", "call_id": "c1", "namespace": "mcp__haskap", "name": "note",
         "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": "Noted."}],
        "tools": [ns]}
    req = rehost.parse(rehost.RESPONSES, doc)
    assert sorted(t.name for t in req.tools) == ["mcp__haskap__note", "read_mcp_resource"]
    assert req.messages[1].calls == [("c1", "mcp__haskap__note", "{}")]
    chat = rehost.to_chat(req, doc)
    assert {t["function"]["name"] for t in chat["tools"]} == {"mcp__haskap__note",
                                                              "read_mcp_resource"}
    answer, _out, _kind = rehost.encode(req, rehost.Turn(
        "", [("c2", "mcp__haskap__note", '{"text": "x"}'), ("c3", "read_mcp_resource", "{}")],
        1, 1))
    first, second = answer["output"]
    assert (first["namespace"], first["name"]) == ("mcp__haskap", "note")
    assert "namespace" not in second and second["name"] == "read_mcp_resource"


def test_side_requests_with_their_own_instructions_keep_their_own_conversation():
    s = proxy.ProxyState({}, generations={})
    token, _ = s.mint(role="entry:x", entry_id="x", ttl=60, adapter="claude-code",
                      rehost="claude_sub")
    g = s.grant_for(token)
    main = _req(SYSTEM, TASK)
    side = _req({"role": "system", "content": "Write a title."}, TASK)
    assert s.conversation(g, main) is s.conversation(g, main)
    assert s.conversation(g, side) is not s.conversation(g, main)


# End to end through a real Proxy: the re-hosted grant's request is answered by its
# conversation (with a fake session), recorded as plan usage, and revoking the grant ends
# the session.
def test_the_proxy_answers_a_rehosted_grant_and_ends_its_session(monkeypatch):
    from harness.runtime import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="subscription"))
    made: list[FakeSession] = []

    def conversation(self, grant, req):
        convs = self.rehosted.setdefault(grant.grant_id, {})
        if req.key not in convs:
            def opener(**kw):
                s = FakeSession([("text", "hi")], kw["tools_socket"])
                made.append(s)
                return s, {}
            convs[req.key] = rehost.Conversation(grant.rehost, req.model, open_session=opener)
        return convs[req.key]

    monkeypatch.setattr(proxy.ProxyState, "conversation", conversation)
    with proxy.Proxy({}, generations={}) as p:
        token, gid = p.state.mint(role="entry:mini", entry_id="mini", ttl=60,
                                  adapter="claude-code", rehost="claude_sub")
        req = urllib.request.Request(
            p.base_url + "/chat/completions", data=json.dumps(_doc(SYSTEM, TASK)).encode(),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            body = json.loads(r.read())
        assert body["choices"][0]["message"]["content"] == "hi"
        call = p.state.calls[-1]
        assert call.provider == "claude-code" and call.billing == "subscription"
        assert call.usage["prompt"] == 10 and call.status == 200
        p.state.revoke(grant_id=gid)
        assert made and made[0].closed


# A plan's client that tells the model its working directory names the entry's, not its own private
# folder (seen live 2026-12-24: Haiku built a whole project in that folder, and the run failed with
# nothing in the project).
def test_the_plan_is_told_where_the_entry_works(monkeypatch):
    from harness.subscription import broker

    given: list[dict] = []

    def opener(**kw):
        given.append(kw)
        return FakeSession([("text", "hi")], kw["tools_socket"]), {}

    monkeypatch.setattr(broker, "session", opener)
    s = proxy.ProxyState({}, generations={})
    token, gid = s.mint(role="entry:mini", entry_id="mini", ttl=60, adapter="claude-code",
                        rehost="claude_sub")
    assert s.set_workdir(gid, "/runs/r1/workspace") and not s.set_workdir("other", "/x")
    req = _req(SYSTEM, TASK)
    s.conversation(s.grant_for(token), req).answer(req)
    assert given[0]["workspace"] == "/runs/r1/workspace"
    s.revoke(grant_id=gid)
    assert not s.set_workdir(gid, "/x")


# How each client says where it works, as its pinned source writes it, in its system prompt or a
# message; only a folder in the entry's own places is taken.
@pytest.mark.parametrize("said", [
    "# Environment\n - Primary working directory: {}\n - Platform: linux",     # Claude Code
    "<env>\n  Working directory: {}\n  Platform: linux\n</env>",              # OpenCode
    "\nCurrent working directory: {}",                                        # pi
    "* Current working directory: {}\n* Git repository root: Not a git repository",  # Copilot CLI
    "The current working directory is `{}`. This should be considered",       # Kimi CLI
    "<environment_context>\n  <cwd>{}</cwd>\n  <shell>bash</shell>",          # Codex
    "<turn-context><working-directory>{}</working-directory></turn-context>", # goose
    "I'm currently working in the directory: {}\nHere is the folder",         # Qwen Code
    "- **Workspace Directories:**\n  - {}\n- **Directory Structure:**",       # Gemini CLI
    "\n\n# Current Workspace Directory ({}) Files\n",                         # Roo Code
])
def test_the_folder_an_entrys_client_says_it_works_in_is_read(said, tmp_path):
    tree = tmp_path / "a & b" / "tree-1"
    text = said.format(str(tree).replace("&", "&amp;") if "<cwd>" in said else tree)
    other = {"role": "user", "content": "The README says: Working directory: /elsewhere\n"}
    for messages in ([{"role": "system", "content": text}, other, TASK],
                     [SYSTEM, other, {"role": "user", "content": text}, TASK]):
        req = _req(*messages)
        assert rehost.works_in(req, [tmp_path]) == str(tree)
        assert rehost.works_in(req, [tree]) == str(tree)
        assert rehost.works_in(req, []) == rehost.works_in(req, [tmp_path / "other"]) == ""


# What a tool printed is not the client's word; nor is a path that leaves the entry's places.
def test_a_folder_named_elsewhere_is_not_taken(tmp_path):
    call = {"role": "assistant", "content": "", "tool_calls": [{
        "id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]}
    out = {"role": "tool", "tool_call_id": "c1", "content": f"Working directory: {tmp_path}/x"}
    assert rehost.works_in(_req(SYSTEM, TASK, call, out), [tmp_path]) == ""
    up = {"role": "user", "content": f"Working directory: {tmp_path}/x/../../y"}
    assert rehost.works_in(_req(SYSTEM, up), [tmp_path]) == ""


# Two agents an orchestrator runs at once on one grant, alike but for their folder: each has a
# session of its own, told its own folder; an agent that says none is told the grant's.
def test_each_agent_of_an_orchestrator_is_told_its_own_folder(monkeypatch, tmp_path):
    from harness.subscription import broker

    given: list[dict] = []

    def opener(**kw):
        given.append(kw)
        return FakeSession([("text", "hi")] * 2, kw["tools_socket"]), {}

    monkeypatch.setattr(broker, "session", opener)
    s = proxy.ProxyState({}, generations={})
    token, gid = s.mint(role="entry:orch", entry_id="orch", ttl=60, rehost="copilot_sub")
    assert s.set_workdir(gid, "", (str(tmp_path),))
    where = [{"role": "user", "content": f"<cwd>{tmp_path}/{n}</cwd>"} for n in (1, 2)]
    convs = []
    for at in (*where, *where):
        req = _req(SYSTEM, at, TASK)
        convs.append(s.conversation(s.grant_for(token), req))
        if len(convs) <= 2:
            convs[-1].answer(req)
    assert convs[0] is convs[2] and convs[1] is convs[3] and convs[0] is not convs[1]
    assert [kw["workspace"] for kw in given] == [f"{tmp_path}/1", f"{tmp_path}/2"]
    req = _req(SYSTEM, TASK)
    s.conversation(s.grant_for(token), req).answer(req)
    assert given[-1]["workspace"] is None
    s.revoke(grant_id=gid)
    assert all(c._session is None for c in convs)


def test_a_rehost_flag_outside_an_entry_is_ignored():
    s = proxy.ProxyState({}, generations={})
    token, _ = s.mint(role="builder", adapter="claude-code", rehost="claude_sub")
    assert s.grant_for(token).rehost == ""


# An entry that ends on a tool call (mini-swe-agent submits with one) never receives the
# answer carrying the turn's usage: closing the conversation cancels the open turn and
# returns the tokens its runtime reports, which revoking the grant records.
def test_closing_an_open_turn_returns_its_tokens_and_revoke_records_them():
    conv, _made = _conv(("call", "bash", {"command": "echo done"}), ("text", "x"))
    conv.answer(_req(SYSTEM, TASK))
    assert conv.close(wait=5) == {"prompt": 10, "output": 3}

    s = proxy.ProxyState({}, generations={})
    token, gid = s.mint(role="entry:mini", entry_id="mini", ttl=60, adapter="claude-code",
                        rehost="claude_sub")
    g = s.grant_for(token)
    req = _req(SYSTEM, TASK)
    conv2, _ = _conv(("call", "bash", {}), ("text", "y"))
    s.rehosted[g.grant_id] = {req.key: conv2}
    conv2.answer(req)
    s.revoke(grant_id=gid)
    row = s.calls[-1]
    assert row.route == "/rehost/turn-end" and row.usage["prompt"] == 10
    assert row.billing == "subscription" and row.provider == "claude-code"


def test_a_model_named_as_a_reference_reaches_the_plan_by_its_own_id():
    # Codex on the Claude plan names the run's model as listed ("anthropic/claude-sonnet-5-5"):
    # the plan's runtime is asked for its own id.
    made = []

    def opener(**kw):
        made.append(kw)
        return FakeSession((("text", "ok"),), kw["tools_socket"]), {}

    conv = rehost.Conversation("claude_sub", "anthropic/claude-sonnet-5-5", open_session=opener)
    conv.answer(_req(SYSTEM, TASK))
    assert made[0]["model"] == "claude-sonnet-5-5"
    assert rehost.bare_model("claude-code/claude-sonnet-5-5") == "claude-sonnet-5-5"


def test_a_model_the_plan_does_not_have_is_not_retried():
    conv, _ = _conv(("fail_detail", ("There's an issue with the selected model "
                     "(anthropic/x). It may not exist or you may not have access to it.")))
    with pytest.raises(rehost.RehostError) as got:
        conv.answer(_req(SYSTEM, TASK))
    assert got.value.status == 400
