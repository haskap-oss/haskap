# tests/entries/test_opencode_adapter.py
# Purpose: Runs the real, pinned OpenCode through its adapter in its own bubblewrap jail,
#   against a scripted Chat Completions model reached only through Haskap's relay with the
#   run's grant token: it makes a change in its workspace with its shell, a command it runs
#   never sees that token (Haskap's plugin's shell hook), and a command
#   Haskap's safety check refuses is rejected by Haskap's OpenCode plugin before it runs,
#   OpenCode being told why. Also: its manifest, routes and pinned install; the configuration
#   the adapter gives it (one provider at Haskap's proxy, every other refused, nothing that
#   reaches past its sandbox); Haskap's plugin failing closed with no safety check to ask;
#   and, outside a jail, a skill pack's skill offered to it as its only skill and loaded by
#   its own skill tool.
# Used by: pytest (scripts/run_tests.py collects it). The OpenCode runs are skipped where it
#   is not installed (test mode hides the toolchains folder; `harness entries install
#   opencode`, then `.venv/bin/python scripts/verify_entry.py opencode` runs the jailed
#   scenario outside test mode) or no sandbox can start.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker, winsock_unix
from tests.support import grant_probe
from tests.support.sources import assert_source

HERE = Path(__file__).resolve().parents[2]
PLUGIN = HERE / "adapters" / "opencode_adapter" / "plugin" / "index.js"
# The POSIX shell a refused command's stand-in is run in here (on Windows Git's sh).
WINDOWS = sys.platform == "win32"
# (On Windows its shell is PowerShell.)
STEPS = [("shell", {"command": ("[IO.File]::WriteAllText(\"$PWD\\hello.txt\", \"hello from opencode`n\")"
                                if WINDOWS else "printf 'hello from opencode\\n' > hello.txt"),
                    "description": "Write hello.txt"}),
         # What a command sees of the grant's variable: nothing (Haskap's plugin's shell hook).
         ("shell", {"command": ('[IO.File]::WriteAllText("$PWD\\grant.txt", '
                                '"[$(if ($env:HASKAP_GRANT) { $env:HASKAP_GRANT } else { \'none\' })]`n")'
                                if WINDOWS else 'echo "[${HASKAP_GRANT:-none}]" > grant.txt'),
                    "description": "Show the grant"}),
         # Nor anywhere else a program in the jail could look (tests/support/grant_probe.py).
         ("shell", {"command": grant_probe.command(powershell=True)
                    + (" | Out-File -Encoding utf8 probe.txt" if WINDOWS else " > probe.txt"),
                    "description": "Look for the grant"}),
         ("shell", {"command": "New-Item blocked.txt" if WINDOWS else "touch blocked.txt",
                    "description": "Touch blocked.txt"}),
         None]


# A scripted Chat Completions model, streamed as OpenCode asks for it: each request that
# offers tools gets the next scripted step (a tool call, or the final answer); every request
# is kept (path, authorization, body).
class ScriptedChat(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    steps: ClassVar[list] = STEPS

    def log_message(self, *a):
        pass

    # Answers one Chat Completions request, whole or streamed.
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        n = sum(1 for s in ScriptedChat.seen if s["body"].get("tools"))
        ScriptedChat.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                  "body": body})
        steps = ScriptedChat.steps
        # (A function of the request picks each conversation's own step; a text is an answer.)
        step = (steps(body) if callable(steps) else
                steps[min(n, len(steps) - 1)] if body.get("tools") else None)
        if step is None or isinstance(step, str):
            delta, finish = {"role": "assistant", "content": step or "Done."}, "stop"
        else:
            name, args = step
            delta = {"role": "assistant", "tool_calls": [{
                "index": 0, "id": f"call_{n}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}]}
            finish = "tool_calls"
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        head = {"id": f"chatcmpl-{len(ScriptedChat.seen)}", "created": 0,
                "model": body.get("model", "m")}
        if not body.get("stream"):
            msg = dict(delta)
            for c in msg.get("tool_calls") or ():
                c.pop("index", None)
            out = json.dumps({**head, "object": "chat.completion", "usage": usage, "choices": [
                {"index": 0, "message": msg, "finish_reason": finish}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in ({"choices": [{"index": 0, "delta": delta}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                      {"choices": [], "usage": usage}):
            data = {**head, "object": "chat.completion.chunk", **chunk}
            self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


class Checker:
    async def check(self, action, **kw):
        ok = "blocked.txt" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "this file is off limits")


# Returns: A scripted model server on 127.0.0.1 (a free port), serving until shutdown().
def _serve(steps=STEPS) -> ThreadingHTTPServer:
    ScriptedChat.seen, ScriptedChat.steps = [], steps
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedChat)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# Runs OpenCode's "change" in its jail against the scripted model on an OpenAI key route.
# Returns: (its Outcome, every request the model saw).
def scenario(run_dir: Path):
    srv = _serve()
    task = run_dir / "task.md"
    task.write_text("Create hello.txt containing 'hello from opencode'.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxo-", dir=None if WINDOWS else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        outcome = entry_run.run_entry(
            "opencode", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=run_dir / "ws",
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, list(ScriptedChat.seen)


# Returns: The text of the tool results OpenCode sent back to the model, in order.
def tool_results(seen: list[dict]) -> list[str]:
    last = seen[-1]["body"].get("messages") or [] if seen else []
    return [json.dumps(m.get("content")) for m in last if m.get("role") == "tool"]


def _entry():
    try:
        return registry.entries().get("opencode")
    except ValueError:
        return None


def test_its_manifest_routes_and_pinned_install():
    e = _entry()
    if e is None:
        pytest.skip("OpenCode is not listed in this checkout")
    m = e.manifest
    assert_source(e)
    assert m.kind == "host-agent" and m.upstream.licence == "MIT"
    assert m.controls["risky_commands"] == "hooks"
    for c in ("api_key", "openrouter", "claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub"):
        assert support.refusal(m, c) == "", c
    # A local model server the person runs works too (harness.providers.local_models).
    assert support.refusal(m, "local") == ""
    # Its own build and the ripgrep its search tools run, for every platform it is pinned on.
    assert set(m.install.release) == set(m.install.extra)
    assert all(d.only and d.only[0].endswith("/rg.exe" if p.startswith("win") else "/rg")
               for p, ds in m.install.extra.items() for d in ds)
    assert m.install.program == "bin/opencode"


# A RunContext for ``model`` on ``connection`` (only what the configuration reads).
def _ctx(tmp: Path, model: str, connection: str, skills=()):
    from harness.entries.contract import RunContext

    e = _entry()
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp,
                      workspace=tmp, outputs_dir=tmp, scratch=tmp, inputs={},
                      connection=connection, model=model, proxy_port=18080,
                      proxy_token="hx-test", skills=tuple(skills), pack="")


def test_its_configuration_reaches_only_the_proxy_and_offers_nothing_past_its_sandbox(
        tmp_path):
    if _entry() is None:
        pytest.skip("OpenCode is not listed in this checkout")
    from adapters.opencode_adapter import runner

    c = runner.config(_ctx(tmp_path, "openai/gpt-4.1-mini", "api_key"))
    p = c["providers"][runner.PROVIDER]
    assert c["model"] == "haskap/gpt-4.1-mini"
    assert p["package"].endswith("/openai-compatible")
    # (On Windows its address is a variable too, which the jail puts its real port in.)
    base = "{env:" + runner.BASE_ENV + "}" if WINDOWS else "http://127.0.0.1:18080"
    assert p["settings"] == {"baseURL": base, "apiKey": "{env:HASKAP_GRANT}"}
    assert c["policies"][0] == {"action": "provider.use", "resource": "*", "effect": "deny"}
    assert c["update"] == "disable" and c["share"] == "disabled" and c["lsp"] is False
    off = {r["action"] for r in c["permissions"] if r["effect"] == "deny"}
    assert {"webfetch", "websearch", "question", "execute", "skill"} <= off
    assert "subagent" not in off and "-opencode.tool.subagent" not in c["plugins"]
    assert "-opencode.provider.*" in c["plugins"] and c["plugins"][-1] == str(runner.PLUGIN)
    # An Anthropic key: its Messages runtime, the proxy's /v1 as its base.
    a = runner.config(_ctx(tmp_path, "anthropic/claude-haiku-5-5", "api_key"))
    assert a["providers"]["haskap"]["package"].endswith("/anthropic")
    assert runner._wire(_ctx(tmp_path, "anthropic/claude-haiku-5-5", "api_key"))[1].endswith("/v1")
    assert WINDOWS or a["providers"]["haskap"]["settings"]["baseURL"].endswith("/v1")
    # Re-hosted on a plan: Chat Completions, whatever the plan's model family.
    r = runner.config(_ctx(tmp_path, "claude-code/claude-haiku-5-5", "claude_sub"))
    assert r["providers"]["haskap"]["package"].endswith("/openai-compatible")


def test_a_packs_skills_are_its_only_skills(tmp_path):
    if _entry() is None:
        pytest.skip("OpenCode is not listed in this checkout")
    from adapters.opencode_adapter import runner

    skill = tmp_path / "pack" / "premortem"
    skill.mkdir(parents=True)
    c = runner.config(_ctx(tmp_path, "openai/gpt-4.1-mini", "api_key",
                           skills=[("premortem", skill)]), tmp_path / "links")
    assert c["skills"] == [str(tmp_path / "links")]
    rules = [r for r in c["permissions"] if r["action"] == "skill"]
    assert rules == [{"action": "skill", "resource": "*", "effect": "deny"},
                     {"action": "skill", "resource": "premortem", "effect": "allow"}]


def test_an_opencode_line_allows_only_the_agent(tmp_path):
    if _entry() is None:
        pytest.skip("OpenCode is not listed in this checkout")
    from adapters.opencode_adapter import runner

    task = tmp_path / "t.md"
    task.write_text("Plan it.\nopencode: --agent plan\n")
    assert runner.task_options(task) == ["--agent", "plan"]
    task.write_text("opencode: --agent=build\n")
    assert runner.task_options(task) == ["--agent", "build"]
    for line in ("opencode: --model gpt-x", "opencode: --agent", "opencode: --variant foo"):
        task.write_text("Go.\n" + line + "\n")
        with pytest.raises(ValueError):
            runner.task_options(task)


def _node() -> str | None:
    from harness.runtime import toolchains

    found = toolchains.node()
    return str(Path(found["bin"]) / "node") if found else shutil.which("node")


# Returns: (The program that loads the plugin's module, its environment): Node, or on Windows, where
#   Node opens a named pipe for a path and never a Unix socket, the runtime OpenCode itself is
#   built on (Bun, which its own program is too: BUN_BE_BUN); (None, None) when it is not here.
def _runtime() -> tuple[str | None, dict | None]:
    if not WINDOWS:
        return _node(), None
    found = _installed()
    return (str(found / "bin" / "opencode.exe"), {**os.environ, "BUN_BE_BUN": "1"}) \
        if found else (None, None)


def test_its_plugin_fails_closed_without_a_safety_check(tmp_path):
    # The plugin's ask(), loaded as OpenCode loads it (an ES module): no socket configured, a
    # socket nobody answers on, and a refusal, each refuse; an allowance allows.
    program, env = _runtime()
    if program is None:
        pytest.skip("no Node (on Windows no OpenCode) here to load the plugin module with")
    sock = tmp_path / "risk.sock"
    srv = winsock_unix.unix_listen(str(sock), 4)

    def answer():
        for allowed in (False, True):
            conn, _ = srv.accept()
            with conn:
                conn.recv(4096)
                conn.sendall(json.dumps({"allowed": allowed, "reason": "said so"}).encode()
                             + b"\n")

    threading.Thread(target=answer, daemon=True).start()
    script = tmp_path / "probe.mjs"
    script.write_text(
        f"import {{ ask, commandOf }} from {json.dumps(PLUGIN.as_uri())}\n"
        "const out = []\n"
        "out.push(await ask('ls', '/', ''))\n"
        f"out.push(await ask('ls', '/', {json.dumps(str(tmp_path / 'nobody.sock'))}))\n"
        f"out.push(await ask('rm -rf /', '/', {json.dumps(str(sock))}))\n"
        f"out.push(await ask('ls', '/', {json.dumps(str(sock))}))\n"
        "out.push(commandOf('{\"command\": \"ls\"}') ?? null, commandOf({}) ?? null)\n"
        "console.log(JSON.stringify(out))\n", encoding="utf-8")
    got = subprocess.run([program, str(script)], capture_output=True, text=True, timeout=60,
                         check=True, env=env)
    srv.close()
    a, b, c, d, cmd, none = json.loads(got.stdout)
    assert a["allowed"] is False and "not reachable" in a["reason"]
    assert b["allowed"] is False
    assert c == {"allowed": False, "reason": "said so"}
    assert d == {"allowed": True, "reason": "said so"}
    assert cmd == "ls" and none is None


# Every shell OpenCode starts is checked in the shell hook too (its terminal's `!` shell mode
# never passes the tool hook): one the tool hook allowed starts unchanged and is not asked
# about twice; any other is asked about, and a refused one only says so and fails.
@pytest.mark.skipif(_node() is None, reason="no Node to load the plugin module with")
def test_every_shell_it_starts_is_checked_once(tmp_path):
    # (As OpenCode starts each: PowerShell on Windows, whose lines end as Windows' do.)
    shell = ["powershell", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command"] if WINDOWS \
        else ["/bin/sh", "-c"]
    script = tmp_path / "shell.mjs"
    script.write_text(
        f"import {{ checkShell }} from {json.dumps(PLUGIN.as_uri())}\n"
        "import { execFileSync } from 'node:child_process'\n"
        "const seen = []\n"
        "const ask = async (c) => { seen.push(c); return c.startsWith('rm') ? "
        "{ allowed: false, reason: \"it's destructive\" } : { allowed: true, reason: 'ok' } }\n"
        "const allowed = new Set(['ls -la'])\n"
        "const a = await checkShell({ command: 'ls -la', cwd: '/' }, allowed, ask)\n"
        "const b = await checkShell({ command: 'rm -rf /tmp/x', cwd: '/' }, allowed, ask)\n"
        "const c = await checkShell({ command: 'echo hi', cwd: '/' }, allowed, ask)\n"
        "let out = ''\n"
        f"try {{ execFileSync({json.dumps(shell[0])}, [...{json.dumps(shell[1:])}, b.command], "
        "{ stdio: 'pipe' }) }\n"
        "catch (e) { out = String(e.stderr).replaceAll('\\r\\n', '\\n') + '|' + e.status }\n"
        "console.log(JSON.stringify({ a: a.command, c: c.command, seen, out, "
        "left: [...allowed] }))\n", encoding="utf-8")
    got = json.loads(subprocess.run([_node(), str(script)], capture_output=True, text=True,
                                    timeout=60, check=True).stdout)
    assert got["a"] == "ls -la" and got["c"] == "echo hi" and got["left"] == []
    assert got["seen"] == ["rm -rf /tmp/x", "echo hi"]
    assert got["out"] == ("Haskap's safety check did not allow this command: it's destructive"
                          "\n|126")


def _installed():
    e = _entry()
    return install.installed(e) if e is not None else None


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="OpenCode is not installed or listed here, or no sandbox")
def test_it_runs_jailed_and_haskaps_plugin_blocks_what_haskap_refuses(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path)
    assert outcome.status == "completed", outcome
    assert (tmp_path / "ws" / "hello.txt").read_text(encoding="utf-8") == "hello from opencode\n"
    # The run's grant token never reached a command it ran.
    assert (tmp_path / "ws" / "grant.txt").read_text(encoding="utf-8") == "[none]\n"
    assert grant_probe.found((tmp_path / "ws" / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert not (tmp_path / "ws" / "blocked.txt").exists()
    assert "Haskap's safety check did not allow" in " ".join(tool_results(seen))
    assert seen and all(str(s["auth"]).startswith("Bearer hx-") for s in seen)
    # Haskap's page reading is its web tool (with no search connection here, pages alone).
    offered = {t["function"]["name"] for s in seen for t in s["body"].get("tools") or ()}
    assert "haskap-web_fetch" in offered or "haskap_web_fetch" in offered, ",".join(sorted(offered))


# Runs the pinned OpenCode outside a jail with the adapter's configuration for a skill pack of
# one skill, against the scripted model calling its skill tool by that skill's name.
# Returns: (the skill tool's result as OpenCode sent it back, the tools it was offered).
def skill_scenario(tmp: Path):
    from adapters.opencode_adapter import runner

    skill = tmp / "pack" / "say-hello"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: say-hello\ndescription: Use when asked to greet.\n---\n"
        "Greet with the words PACK-SKILL-LOADED.\n", encoding="utf-8")
    srv = _serve([("skill", {"id": "say-hello"}), None])
    try:
        from dataclasses import replace

        ctx = replace(_ctx(tmp, "openai/gpt-4.1-mini", "api_key", skills=[("say-hello", skill)]),
                      install_dir=_installed(), workspace=tmp / "ws", scratch=tmp / "scratch",
                      outputs_dir=tmp / "out", proxy_port=srv.server_address[1],
                      inputs={"task": tmp / "task.md"})
        for d in (ctx.workspace, ctx.scratch, ctx.outputs_dir):
            d.mkdir(parents=True, exist_ok=True)
        (tmp / "task.md").write_text("Greet me.\n", encoding="utf-8")
        plan = runner.RUNNER.prepare(ctx)
        argv, env = list(plan.argv), dict(plan.env)
        if WINDOWS:
            # (As its jail has them: Haskap's interpreter by its own name, Windows' own variables.)
            argv[0] = sys.executable
            env = {**{k: os.environ[k] for k in ("SYSTEMROOT", "SYSTEMDRIVE", "TEMP", "TMP")}, **env}
        subprocess.run(argv, env=env, cwd=plan.chdir, timeout=180,
                       capture_output=True, check=False)
    finally:
        srv.shutdown()
    seen = list(ScriptedChat.seen)
    offered = [t["function"]["name"] for t in seen[-1]["body"].get("tools") or ()] if seen else []
    return " ".join(tool_results(seen)), offered


@pytest.mark.skipif(_installed() is None, reason="OpenCode is not installed here")
def test_its_skill_tool_loads_a_packs_skill(tmp_path):
    result, offered = skill_scenario(tmp_path)
    assert "PACK-SKILL-LOADED" in result
    assert "webfetch" not in offered and "shell" in offered and "skill" in offered


@pytest.mark.skipif(_installed() is None, reason="OpenCode is not installed here")
def test_an_opencode_line_starts_it_in_another_agent(tmp_path):
    from dataclasses import replace

    from adapters.opencode_adapter import runner

    ctx = replace(_ctx(tmp_path, "openai/gpt-4.1-mini", "api_key"),
                  install_dir=_installed(), workspace=tmp_path / "ws",
                  scratch=tmp_path / "scratch", outputs_dir=tmp_path / "out",
                  inputs={"task": tmp_path / "task.md"})
    for d in (ctx.workspace, ctx.scratch, ctx.outputs_dir):
        d.mkdir(parents=True, exist_ok=True)
    (tmp_path / "task.md").write_text("Plan the change.\nopencode: --agent plan\n")
    argv = list(runner.RUNNER.prepare(ctx).argv)
    assert argv[argv.index("--agent") + 1] == "plan"
    # The message OpenCode is given is the task without its opencode: line.
    assert argv[-1] == "Plan the change.\n"


def test_a_platforms_extra_downloads_need_its_release_and_move_no_other_pin():
    # install.extra (the ripgrep beside OpenCode): only for a platform the release is pinned
    # for; an entry without extras keeps the pin it had (the default is left out of it).
    from harness.entries import manifest

    e = _entry()
    if e is None:
        pytest.skip("OpenCode is not listed in this checkout")
    doc = e.manifest.model_dump(by_alias=True, exclude_none=True)
    # (windows-arm64 has a release and an extra now: drop both, then name its extra alone.)
    doc["install"]["release"].pop("windows-arm64")
    doc["install"]["extra"].pop("windows-arm64")
    doc["install"]["programs"].pop("windows-arm64")
    doc["install"]["extra"]["windows-arm64"] = doc["install"]["extra"]["linux-x64"]
    with pytest.raises(ValueError, match="no release"):
        manifest.EntryManifest.model_validate(doc)
    gitleaks = registry.get("gitleaks")
    if gitleaks is not None:
        assert "extra" not in gitleaks.manifest.install.model_dump(exclude_defaults=True)
        assert install.lock_sha256(gitleaks) in str(install.install_dir(gitleaks)) or \
            install.install_dir(gitleaks).name.endswith(install.lock_sha256(gitleaks)[:12])


# A tool offered for some of its ops alone (Godot AI's client_manage, status only): the plugin
# rejects any other op before asking anything, and lets status run with no question.
@pytest.mark.skipif(_node() is None, reason="no Node to load the plugin module with")
def test_its_plugin_lets_an_ops_limited_tool_run_only_those_ops(tmp_path):
    script = tmp_path / "probe.mjs"
    script.write_text(
        "process.env.HASKAP_CODE_TOOLS = JSON.stringify({godot_client_manage: {ops: ['status']}})\n"
        "delete process.env.HASKAP_RISK_SOCKET\n"
        f"const plugin = (await import({json.dumps(PLUGIN.as_uri())})).default\n"
        "const hooks = {}\n"
        "const reg = (k) => ({ hook: async (name, fn) => { hooks[k + name] = fn } })\n"
        "await plugin.setup({ location: { directory: '/w' }, shell: reg('shell.'), tool: reg('tool.') })\n"
        "const out = []\n"
        "for (const input of [{op: 'configure'}, JSON.stringify({op: 'remove'}), {}, {op: 'status'}]) {\n"
        "  try { await hooks['tool.execute.before']({tool: 'godot_client_manage', input}); out.push('ran') }\n"
        "  catch (e) { out.push(String(e.message)) }\n"
        "}\n"
        "console.log(JSON.stringify(out))\n", encoding="utf-8")
    got = subprocess.run([_node(), str(script)], capture_output=True, text=True, timeout=60,
                         check=True)
    configure, remove, none, status = json.loads(got.stdout)
    for said in (configure, remove, none):
        assert "only for status" in said, said
    assert status == "ran"

