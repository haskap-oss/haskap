# tests/entries/test_claude_code_adapter.py
# Purpose: Checks the Claude Code entry: a proprietary program listed without a copy of its
#   source, pinned by its binary (its version must be the pinned toolchain's); on a Claude
#   plan it is the plan's own client, reached through an allow-list gate to Anthropic alone
#   with its own sign-in in its sandbox, which the broker binds for it and for no other
#   entry; on an API key through Haskap's proxy with the run's grant token; and the real, pinned
#   Claude Code run jailed against a stand-in model: it makes its change, no command of its
#   finds the run's grant anywhere in the jail, and its commands end with their own exit codes.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py claude-code.

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, manifest, registry, support
from tests.support import grant_probe
from tests.support.sources import assert_source


def _entry():
    return registry.entries().get("claude-code")


def _doc(**over) -> dict:
    doc = _entry().manifest.model_dump(by_alias=True)
    for k, v in over.items():
        doc[k] = v
    return doc


def test_it_is_listed_without_a_source_copy_and_pinned_by_its_binary():
    e = _entry()
    assert e.source_dir is None and e.manifest.source is None
    assert e.manifest.upstream.commit == "" and e.manifest.pin == e.manifest.upstream.tag
    assert_source(e)
    # Its pinned Windows x64 build runs in Windows' sandbox too.
    assert "windows-x64" in e.manifest.platforms


def test_its_version_must_be_the_pinned_binarys(monkeypatch):
    from harness.entries import install

    monkeypatch.setattr(install, "declared_version", lambda t: "9.9.9")
    assert "tested with" in _entry().source_refusal()


def test_only_a_proprietary_binary_may_have_no_source():
    doc = _doc()
    doc["upstream"] = {**doc["upstream"], "licence": "MIT"}
    with pytest.raises(ValueError, match="only a proprietary program"):
        manifest.EntryManifest.model_validate(doc)
    doc = _doc()
    doc["upstream"] = {**doc["upstream"], "tag": ""}
    with pytest.raises(ValueError, match="pinned version"):
        manifest.EntryManifest.model_validate(doc)


def test_on_a_claude_plan_it_is_the_plans_own_client_through_a_gate():
    m = _entry().manifest
    assert support.refusal(m, "claude_sub") == ""
    assert support.refusal(m, "api_key") == ""
    assert support.NATIVE_WAY["claude_sub"] == "gate"
    assert set(support.NATIVE_HOSTS["claude_sub"]) >= {"api.anthropic.com"}
    assert m.sandbox.signin == "claude-code"
    # On the ChatGPT plan it is not the plan's client: it is re-hosted there instead.
    assert m.models.connections["chatgpt_sub"] == "rehost"
    assert support.refusal(m, "chatgpt_sub") == ""


# The broker binds a plan's sign-in folder only for an entry whose manifest keeps that
# sign-in, and only when the run asks for it; any other entry asking to write there is
# refused.
@pytest.mark.parametrize("signin,asked,ok", [
    pytest.param("claude-code", True, True, marks=pytest.mark.skipif(
        sys.platform == "win32", reason="its launch runs /bin/true in a Linux or macOS jail")),
    ("claude-code", False, False),
    ("", True, False)])
def test_the_broker_binds_the_sign_in_only_for_its_own_client(tmp_path, monkeypatch, signin,
                                                              asked, ok):
    from harness.entries import install
    from harness.subscription import claude_code

    signin_dir = tmp_path / "claude-config"
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (signin_dir, inst, ws, ptmp):
        d.mkdir(parents=True)
    (ptmp / "relay.sock").touch()
    fake = SimpleNamespace(
        id="x", source_dir=None, adapter_dir=tmp_path,
        manifest=SimpleNamespace(name="X", sandbox=SimpleNamespace(signin=signin)))
    monkeypatch.setattr(registry, "get", lambda i, base=None: fake)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    monkeypatch.setattr(claude_code, "config_dir", lambda profile=None: signin_dir)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": "x", "signin": asked, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": [],
                    "rw": [str(ws), str(signin_dir)]}}
    if ok:
        cmd, _env, _tok = b.command(req)
        if sys.platform == "darwin":
            # Granted writable in the jail's Seatbelt policy, at the place it really is.
            assert (f'(allow file-write* (subpath {json.dumps(os.path.realpath(signin_dir))}))'
                    in cmd[2])
        else:
            assert str(signin_dir) in cmd
    else:
        with pytest.raises(broker.Refused, match="may not write"):
            b.command(req)


# The Mac app lives at "/Applications/Haskap OSS.app": the meter hook's command line keeps a
# folder with a space in it as one argument, so Claude Code's hooks find their script.
def test_the_meter_hook_survives_a_folder_with_a_space(tmp_path):
    import shlex

    from adapters.claude_code_adapter import runner
    from harness.entries import meter_service

    shared = tmp_path / "Haskap OSS.app" / "injail"
    hooks = runner._meter_hooks(shared)
    for entries in hooks.values():
        for e in entries:
            for h in e["hooks"]:
                if sys.platform == "win32":
                    # PowerShell's line: the script one quoted argument, then the socket the
                    # jail shows, by its variable.
                    assert h["shell"] == "powershell"
                    assert f"'{shared / runner.METER_HOOK}' $env:{runner.METER_SOCKET_ENV};" \
                        in h["command"]
                    continue
                argv = shlex.split(h["command"])
                assert argv[:2] == ["/usr/bin/python3", "-I"]
                assert argv[2] == str(shared / runner.METER_HOOK)
                assert argv[3] == str(meter_service.SOCKET_INSIDE)


def _ready() -> bool:
    from harness.subscription import claude_code
    from tests.entries.test_run_entry import _bwrap_works

    try:
        return claude_code.installed() is not None and _bwrap_works()
    except Exception:  # noqa: BLE001 - not installed here
        return False


# A stand-in Anthropic Messages API on loopback, in the place of Haskap's proxy: Claude Code is
#   asked to run each of ``commands`` in turn, by ``tool``, then finishes.
class _Model:
    def __init__(self, tool: str, commands: list[str]) -> None:
        from tests.entries.test_host_subagents import _results
        from tests.support.claude_standin import _message, _sse

        self.seen: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))
                                  or b"{}")
                outer.seen.append(body)
                n = _results(body)
                blocks, stop = [{"type": "text", "text": "Done."}], "end_turn"
                if body.get("tools") and n < len(commands):
                    blocks, stop = [{"type": "tool_use", "name": tool, "input": {
                        "command": commands[n], "description": "look"}}], "tool_use"
                data = _sse(_message(str(body.get("model") or "claude"), blocks, stop))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.mark.skipif(not _ready(), reason="the pinned Claude Code is not installed here, or no "
                                         "sandbox")
def test_it_runs_jailed_and_no_command_of_its_finds_the_grant(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker

    asked = []

    class Checker:
        async def check(self, action, **kw):
            asked.append(action.command)
            return risk_checker.Decision("refuse-me" not in action.command, "for the test")

    windows = sys.platform == "win32"
    write = "'made' | Out-File -Encoding ascii made.txt" if windows else "echo made > made.txt"
    probe = grant_probe.command(powershell=True) + (
        " | Out-File -Encoding ascii probe.txt" if windows else " > probe.txt")
    # A program its shell finds on PATH (on Windows cmd, which PowerShell finds there alone).
    found = 'cmd /c "echo by-path>found.txt"' if windows else "sh -c 'echo by-path > found.txt'"
    model = _Model("PowerShell" if windows else "Bash",
                   [write, "echo refuse-me > refused.txt", probe, found])
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Write made.txt.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "claude-code", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=model.port, provider="anthropic", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="anthropic/claude-sonnet-5-5", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        model.server.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    said = [c for body in model.seen[-1:] for m in body["messages"] if m["role"] == "user"
            for c in (m["content"] if isinstance(m["content"], list) else [])]
    assert outcome.status == "completed", (outcome, said)
    assert (ws / "made.txt").is_file(), said
    assert (ws / "made.txt").read_text(encoding="utf-8").strip() == "made", said
    assert not (ws / "refused.txt").exists() and any("refuse-me" in c for c in asked)
    assert (ws / "found.txt").read_text(encoding="utf-8").strip() == "by-path", said
    probed = (ws / "probe.txt").read_text(encoding="utf-8")
    assert grant_probe.found(probed) == "none", probed


# Its shell's commands end with their own exit codes in the jail: one that succeeds is no error,
# and one that fails says its own code. (On Windows its PowerShell tool runs each through cmd.exe,
# which the jail's debugger once ended at its end with an exception's code: "Exit code 8" for
# every command, harness.runtime.windows_exec_guard.)
@pytest.mark.skipif(not _ready(), reason="the pinned Claude Code is not installed here, or no "
                                         "sandbox")
def test_its_commands_end_with_their_own_exit_codes(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "for the test")

    windows = sys.platform == "win32"
    model = _Model("PowerShell" if windows else "Bash",
                   ["Write-Output hi", "Write-Output three; exit 3"] if windows
                   else ["echo hi", "echo three; exit 3"])
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Run two commands.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "claude-code", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=model.port, provider="anthropic", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="anthropic/claude-sonnet-5-5", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        model.server.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    said = [c for body in model.seen[-1:] for m in body["messages"] if m["role"] == "user"
            for c in (m["content"] if isinstance(m["content"], list) else [])
            if c.get("type") == "tool_result"]
    assert outcome.status == "completed", (outcome, said)
    text = [c["content"] if isinstance(c["content"], str)
            else "".join(p.get("text", "") for p in c["content"]) for c in said]
    assert len(said) == 2, said
    assert not said[0].get("is_error") and text[0].strip() == "hi", said
    assert said[1].get("is_error") and text[1].startswith("Exit code 3"), said
    assert "three" in text[1], said
