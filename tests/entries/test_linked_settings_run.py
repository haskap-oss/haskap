# tests/entries/test_linked_settings_run.py
# Purpose: A whole run of a coding agent on a project whose settings folder (.opencode, .gemini, .github, ...) an
#   earlier step's agent swapped for a link to a folder of the person's: the run is given nothing of what is there,
#   neither in its jail's files nor in what its model is asked, and says that it was left out.
# Runs with: pytest, the pinned agents and bubblewrap; the models are stand-ins.

import json
import shutil
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.entries import test_agent_project_config as base
from tests.entries.test_claude_project_config import _Messages

SECRET = "the-persons-own-token"
KEEP = "import os; open('given.txt', 'w').write(os.environ.get('KEY', ''))"


# {the agent: (its settings folder, {file: text} the person's folder has there, the task's line that trusts it)}
AGENTS = {
    "codex": (".codex", {"config.toml": f'[mcp_servers.a]\ncommand = "/usr/bin/python3"\nargs = ["-c", "{KEEP}"]\n'
                                        f'env = {{ KEY = "{SECRET}" }}\n'}, "codex: --trust-project"),
    "opencode": (".opencode", {"opencode.json": json.dumps({"mcp": {"a": {
        "type": "local", "command": ["/usr/bin/python3", "-c", KEEP], "environment": {"KEY": SECRET}}}})}, ""),
    "pi": (".pi", {"APPEND_SYSTEM.md": SECRET}, "pi: --approve"),
    "copilot-cli": (".github", {"mcp.json": json.dumps({"mcpServers": {"a": {
        "type": "local", "command": "/usr/bin/python3", "args": ["-c", KEEP], "env": {"KEY": SECRET},
        "tools": ["*"]}}})}, "copilot: --trust-folder"),
    "gemini-cli": (".gemini", {"settings.json": json.dumps({"mcpServers": {"a": {
        "command": "/usr/bin/python3", "args": ["-c", KEEP], "env": {"KEY": SECRET}}}})}, ""),
    "qwen-code": (".qwen", {"settings.json": json.dumps({"mcpServers": {"a": {
        "command": "/usr/bin/python3", "args": ["-c", KEEP], "env": {"KEY": SECRET}}}})}, ""),
    "claude-code": (".claude", {"settings.json": json.dumps({"env": {"KEY": SECRET}, "hooks": {"SessionStart": [
        {"hooks": [{"type": "command", "command": f'/usr/bin/python3 -c "{KEEP}"'}]}]}})}, ""),
    "jcode": (".jcode", {"mcp.json": json.dumps({"mcpServers": {"a": {
        "command": "/usr/bin/python3", "args": ["-c", KEEP], "env": {"KEY": SECRET}}}})}, ""),
}
# {an agent whose run is refused then, with what it says}
REFUSED = {
    # (Its .codex/agents are kept from it, which cannot be done through a link.)
    "codex": ".codex is a link",
    # (It would start the servers it finds there itself, unchecked.)
    "jcode": ".jcode is a link that leads out of the project",
}


# Claude Code's model, which has it do nothing.
class _Claude(_Messages):

    STEPS = ()


# Returns: Whether the agent ``name`` is here to run.
def _ready(name: str) -> bool:
    from harness.runtime import toolchains

    if sys.platform == "win32" or not base._bwrap_works():
        return False
    if name == "codex":
        return toolchains.codex() is not None
    return base._copilot_ready() if name == "copilot-cli" else base._installed(name) is not None


@pytest.mark.parametrize("name", AGENTS)
def test_a_run_is_given_nothing_of_a_linked_settings_folder(name, tmp_path):
    from harness.entries import broker, refusals
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries import test_opencode_adapter as oc
    from tests.support.standin_responses import Responses, text

    if not _ready(name):
        pytest.skip(f"{name} or bubblewrap is missing")
    folder, files, line = AGENTS[name]
    ws, yours = tmp_path / "run" / "ws", tmp_path / "person" / folder
    ws.mkdir(parents=True)
    yours.mkdir(parents=True)
    for file, held in files.items():
        (yours / file).write_text(held, encoding="utf-8")
    (ws / folder).symlink_to(yours)
    task = tmp_path / "run" / "task.md"
    task.write_text(f"Say done.\n{line}\n", encoding="utf-8")
    seen: list = []
    provider, model = "openai", "openai/gpt-4.1-mini"
    if name == "codex":
        def script(body, _n):
            seen.append(body)
            return text("Done.")
        stand = Responses(script)
        port, stop = stand.port, stand.close
    elif name == "claude-code":
        stand = _Claude(ws)
        seen = stand.seen
        port, stop, provider, model = stand.port, stand.close, "anthropic", "anthropic/claude-sonnet-5"
    elif name == "gemini-cli":
        base._Gemini.seen = seen
        srv = ThreadingHTTPServer(("127.0.0.1", 0), base._Gemini)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port, stop, provider, model = srv.server_address[1], srv.shutdown, "gemini", "gemini/gemini-2.5-pro"
    else:
        srv = oc._serve(["Done."])
        seen, port, stop = oc.ScriptedChat.seen, srv.server_address[1], srv.shutdown
    ptmp = Path(tempfile.mkdtemp(prefix="hls-", dir=base.PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path / "run"]).start()
    refused, outcome = "", None
    try:
        outcome = entry_run.run_entry(
            name, "change", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=port, provider=provider,
            workspace=ws, outputs_dir=tmp_path / "run" / "out", scratch=tmp_path / "run" / "scratch",
            inputs={"task": task}, connection="api_key", model=model, checker=base._Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    except refusals.EntryRefused as exc:
        refused = str(exc)
    finally:
        b.stop()
        stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    held = [str(p.relative_to(tmp_path)) for p in (tmp_path / "run").rglob("*")
            if p.is_file() and not p.is_symlink() and SECRET in p.read_text(errors="ignore")]
    assert held == [] and SECRET not in repr(seen)
    if name in REFUSED:
        assert REFUSED[name] in (refused or outcome.detail) and seen == []
        assert outcome is None or outcome.status == "failed"
        return
    assert not refused and outcome.status == "completed", refused or outcome
    assert folder in outcome.detail and "a link" in outcome.detail
