# tests/subscriptions/test_told_folder.py
# Purpose: What each plan's own pinned client tells the model of where it works, when it answers a
#   catalog entry's requests (re-hosting, harness.entries.rehost): read from the requests the real
#   client sends to a local stand-in of its provider, over two turns with a tool call. The GitHub
#   Copilot CLI and Claude Code (here on the GLM Coding Plan) name a working directory: it is the
#   entry's, never Haskap's private folder, and nothing of the entry's folder is read or changed.
#   The Kimi Code CLI, the Antigravity CLI and Codex name none at all: nothing they send names a
#   folder of Haskap's. An orchestrator's agent is told the folder its own requests say it works
#   in. Where no empty folder can be shown at the entry's place (a Mac, Windows), the instructions
#   name it.
# Used by: pytest (scripts/run_tests.py collects it); each client's test where that pinned client is
#   installed.

from __future__ import annotations

import http.server
import json
import re
import socketserver
import sys
import threading

import pytest

from harness.entries import rehost
from harness.runtime import proxy, toolchains
from tests.support import glm_coding_fixture
from tests.support.kimi_fixture import needs_real_cli
from tests.support.plan_standin import needs_codex

glm = glm_coding_fixture.glm  # the GLM Coding Plan, stood in
BASH = {"type": "function", "function": {
    "name": "bash", "description": "Run a command",
    "parameters": {"type": "object", "properties": {"command": {"type": "string"}}}}}
SYSTEM = {"role": "system", "content": "You are an agent. Use the bash tool."}
SECRET = "NOTHING-OF-THE-PROJECT-IS-READ"
LINUX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the Linux sandbox")


# The entry's folder, with files a client that read its working directory would send on.
@pytest.fixture
def project(tmp_path):
    p = tmp_path / "project"
    p.mkdir()
    for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "README.md"):
        (p / name).write_text(SECRET, encoding="utf-8")
    return p


# Two turns of an entry's conversation on plan ``connection`` as Haskap's proxy holds it, on a grant
#   whose entry works in ``project``: a call of its bash tool and the answer, then one more
#   message. ``said`` is more of the entry's system prompt; ``at``, ``places`` the grant's folders.
# Returns: The boundary the plan's runtime recorded.
def _two_turns(connection, model, project, *, said="", at=None, places=()):
    state = proxy.ProxyState({}, generations={})
    token, gid = state.mint(role="entry:mini", entry_id="mini", ttl=600, rehost=connection)
    assert state.set_workdir(gid, str(project) if at is None else at, places)
    system = {**SYSTEM, "content": SYSTEM["content"] + said}
    messages = [system, {"role": "user", "content": "Make hello.txt"}]

    def ask():
        req = rehost.parse(rehost.CHAT, {"model": model, "messages": messages, "tools": [BASH]})
        conv = state.conversation(state.grant_for(token), req)
        answer = rehost.encode(req, conv.answer(req))[0]["choices"][0]["message"]
        messages.append(answer)
        return conv, answer

    before = sorted(p.name for p in project.iterdir())
    try:
        _conv, first = ask()
        (call,) = first["tool_calls"]
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": "(no output)"})
        conv, second = ask()
        assert second["content"] == "Done."
        messages.append({"role": "user", "content": "And now say it again."})
        again, third = ask()
        assert again is conv and conv.turns == 2 and third["content"] == "Done."
        boundary = dict(conv._session.server.boundary)
    finally:
        state.revoke(grant_id=gid)
    assert sorted(p.name for p in project.iterdir()) == before
    return boundary


# Returns: The text of every request in ``bodies``, checked to hold nothing of the entry's files.
def _sent(bodies) -> list[str]:
    out = [json.dumps(b) for b in bodies]
    assert len(out) >= 3 and all(SECRET not in t for t in out)
    return out


# ------------------------------------------------------------------ GitHub Copilot

# A stand-in for a Chat Completions provider, which the real GitHub Copilot CLI is pointed at by its
# own documented setting (`copilot help providers-env`): the first request calls the entry's tool,
# every other says "Done.". ``bodies`` are the requests it was sent.
class Chat:
    def __init__(self):
        self.bodies: list[dict] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)))
                outer.bodies.append(body)
                delta = {"role": "assistant", "content": "Done."}
                if len(outer.bodies) == 1:
                    delta = {"role": "assistant", "tool_calls": [{
                        "index": 0, "id": "call_1", "type": "function", "function": {
                            "name": "haskap-bash",
                            "arguments": json.dumps({"command": "touch hello.txt"})}}]}
                rows = [{"delta": delta, "finish_reason": None},
                        {"delta": {}, "finish_reason": "tool_calls" if len(outer.bodies) == 1
                         else "stop"}]
                data = "".join("data: " + json.dumps(
                    {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m",
                     "choices": [{"index": 0, **r}],
                     "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}})
                    + "\n\n" for r in rows).encode() + b"data: [DONE]\n\n"
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# The pinned GitHub Copilot CLI itself, offline: its model provider the stand-in, no sign-in.
@pytest.fixture
def copilot_model(monkeypatch):
    from harness.subscription import copilot_cli, copilot_signin

    if toolchains.copilot() is None:
        pytest.skip("the pinned GitHub Copilot CLI is not installed (./setup.sh install copilot)")
    chat = Chat()
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.delenv(copilot_cli.STANDIN_ENV, raising=False)
    monkeypatch.setattr(copilot_cli, "refusal", lambda: "")
    monkeypatch.setattr(copilot_signin, "run_refusal", lambda: "")
    env = copilot_cli.env
    monkeypatch.setattr(copilot_cli, "env", lambda **kw: env(**{
        **kw, "COPILOT_PROVIDER_BASE_URL": chat.url, "COPILOT_MODEL": "gpt-4.1",
        "COPILOT_OFFLINE": "true"}))
    yield chat
    chat.close()


# Returns: The working directory each request's system prompt names, as the CLI writes it.
def _copilot_cwd(bodies) -> set[str]:
    return {m for b in bodies for m in re.findall(r"\* Current working directory: (.+)",
                                                   b["messages"][0]["content"])}


# Before, it named Haskap's folder for the CLI (.../copilot/work), as Claude Code did.
@LINUX
@pytest.mark.toolchain
def test_the_copilot_cli_names_the_entrys_folder(copilot_model, project):
    boundary = _two_turns("copilot_sub", "gpt-4.1", project)
    from harness.subscription import copilot_cli, copilot_runtime

    assert _copilot_cwd(copilot_model.bodies) == {str(project)}
    for text in _sent(copilot_model.bodies):
        assert str(copilot_cli.work_dir()) not in text
        # The session's folder it also names is said to be out of the tools' reach.
        assert json.dumps(copilot_runtime.SESSION_FOLDER_NOTE)[1:-1] in text
    assert boundary["working_dir"] == str(project) and boundary["working_dir_empty"] is True


# An orchestrator's agent works in a folder of its own (a worktree, a review folder), which its own
# client says: that one is named, not the folder the orchestrator runs in.
@LINUX
@pytest.mark.toolchain
def test_an_orchestrators_agent_is_told_its_own_folder(copilot_model, project, tmp_path):
    tree = project / "attempts" / "1"
    tree.mkdir(parents=True)
    _two_turns("copilot_sub", "gpt-4.1", project, at=str(tmp_path), places=(str(project),),
               said=f"\n - Primary working directory: {tree}\n")
    assert _copilot_cwd(copilot_model.bodies) == {str(tree)}


# On Windows and a Mac nothing can be shown empty at the entry's place: the instructions name it.
def test_the_copilot_instructions_name_the_folder_where_none_is_shown(monkeypatch, project):
    from harness.subscription import copilot_runtime, shown_folder

    with monkeypatch.context() as m:
        m.setattr(shown_folder.sys, "platform", "win32")
        rt = copilot_runtime.CopilotRuntime(instructions="ROLE", workspace=project)
    assert rt.instructions.startswith("ROLE") and f"directory is {project}:" in rt.instructions
    assert copilot_runtime.CopilotRuntime(instructions="ROLE").instructions == "ROLE"


# ------------------------------------------------------------------ the GLM Coding Plan

@LINUX
@pytest.mark.toolchain
@glm_coding_fixture.needs_claude()
def test_claude_code_names_the_entrys_folder(glm, project):
    from harness.subscription import claude_code

    glm.world.queue({"tool": "mcp__haskap__bash", "input": {"command": "touch hello.txt"}},
                    {"text": "Done."}, {"text": "Done."})
    boundary = _two_turns("glm_sub", "glm-5.3", project)
    texts = _sent([m["body"] for m in glm.world.messages])
    assert {m for t in texts for m in re.findall(r"Primary working directory: ([^\\]+)", t)} \
        == {str(project)}
    assert not any(str(claude_code.home(claude_code.GLM_CODING)) in t for t in texts)
    assert boundary["working_dir"] == str(project)


# Where Claude Code runs in its own private folder (a Mac's sandboxes, Windows), instructions name
# the entry's folder, and its jail asks for no empty folder there, which Windows cannot make.
@pytest.mark.toolchain
@glm_coding_fixture.needs_claude()
def test_claude_codes_instructions_name_the_folder_where_none_is_shown(glm, monkeypatch, project):
    from harness.subscription import claude_code, claude_runtime, shown_folder

    with monkeypatch.context() as m:
        m.setattr(shown_folder.sys, "platform", "win32")
        assert claude_code.placeholder_dir(project) is None
    seen = []
    flags = claude_runtime.flags
    monkeypatch.setattr(claude_runtime, "flags", lambda **kw: seen.append(kw) or flags(**kw))
    monkeypatch.setattr(claude_code, "placeholder_dir", lambda *_a: None)
    for workspace, named in ((project, True), (None, False)):
        rt = claude_runtime.ClaudeRuntime(instructions="ROLE", workspace=workspace)
        monkeypatch.setattr(rt, "_command", lambda _argv: (_ for _ in ()).throw(
            claude_code.Unavailable("not started here")))
        sid = rt.start_thread(model="glm-5.3", instructions="ROLE")["id"]
        assert rt.run_turn(sid, [], output_schema=None).status == "failed"
        assert (f"directory is {project}:" in seen[-1]["instructions"]) is named


# ------------------------------------------------------------------ clients that name no folder

@pytest.mark.toolchain
@needs_real_cli()
def test_the_kimi_code_cli_names_no_folder(kimi, project):
    from harness import paths
    from tests.support.kimi_world import reply_call, reply_text

    kimi.real()
    kimi.world.script = lambda body, n: reply_text("Done.") if any(
        m.get("role") == "tool" for m in body["messages"]) else reply_call(
            "mcp__haskap__bash", {"command": "touch hello.txt"})
    kimi.sign_in()
    _two_turns("kimi_sub", "k3", project)
    for text in _sent([r["body"] for r in kimi.world.chat_requests()]):
        assert str(paths.kimi_code_home()) not in text and "working directory" not in text.lower()


@pytest.mark.toolchain
@pytest.mark.skipif(toolchains.antigravity() is None,
                    reason="the pinned Antigravity CLI is not installed "
                           "(./setup.sh install antigravity)")
def test_the_antigravity_cli_names_no_folder(monkeypatch, tmp_path, project):
    from harness.subscription import antigravity_signin
    from tests.support.gemini_standin import GeminiStandin, call, text

    model = GeminiStandin([call("mcp_haskap_bash", command="touch hello.txt"), text("Done."),
                           text("Done.")])
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv("HASKAP_ANTIGRAVITY_HOME", str(tmp_path / "antigravity"))
    monkeypatch.setenv("HASKAP_ANTIGRAVITY_STANDIN_MODEL", model.url)
    monkeypatch.setattr(antigravity_signin, "run_refusal", lambda: "")
    try:
        _two_turns("antigravity_sub", "gemini-3.8-flash-low", project)
    finally:
        model.close()
    for said in _sent([r["body"] for r in model.requests]):
        assert str(tmp_path) not in said and "working directory" not in said.lower()


@pytest.mark.toolchain
@needs_codex()
def test_codex_on_the_chatgpt_plan_names_no_folder(monkeypatch, tmp_path, project):
    from harness import paths
    from tests.support.plan_standin import PlanWorld
    from tests.support.standin_responses import call, text

    world = PlanWorld(tmp_path / "switches")
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(world.api, "script", lambda body, n: text("Done.") if any(
        str(i.get("type")).endswith("call_output") for i in body["input"]) else call(
            "bash", {"command": "touch hello.txt"}, namespace="mcp__haskap"), raising=False)
    world.sign_in()
    try:
        _two_turns("chatgpt_sub", "gpt-5.6-terra", project)
        sent = _sent([r["body"] for r in world.api.requests if r["body"]])
    finally:
        world.api.close()
        world.auth.close()
    for said in sent:
        assert str(paths.codex_home()) not in said and "<cwd>" not in said


# ------------------------------------------------------------------ the place itself

@LINUX
def test_an_empty_folder_is_shown_only_at_a_place_of_its_own(tmp_path):
    from harness.subscription import shown_folder

    assert shown_folder.place(tmp_path / "ws" / "..") == tmp_path
    for no in ("", "relative", "/", "/usr/src/x", "/etc", "/run/user", "/a\nb", tmp_path / "own/x"):
        assert shown_folder.place(no, [tmp_path / "own"]) is None, no
    assert shown_folder.note("") == "" == shown_folder.note("/a\nb")
