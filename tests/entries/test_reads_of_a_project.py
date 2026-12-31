# tests/entries/test_reads_of_a_project.py
# Purpose: What an adapter reads of a project on Haskap's side, before the tool's jail starts, where an agent wrote
#   in that project before: a pipe left under a file's name is never waited for, and a link that leads out of the
#   project gives nothing of what it leads to (adapters/_shared/injail/plain_file.py).
# Runs with: pytest.

import os
import sys
import threading
from pathlib import Path

import pytest

SECRET = "not-of-the-project"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="there are no pipes, and links need rights")


# What an adapter reads, each with the file read of it and what a call of it on the project ``ws`` gives (``out``: an
#   empty folder).
def _codex(ws, out):
    from adapters.codex_adapter import own_runs

    return own_runs.project_roles(ws, out / "roles")[0], [p.read_text() for p in out.rglob("*.toml")]


def _claude_hosts(ws, out):
    from adapters._shared.injail import claude_project_mcp

    return claude_project_mcp.url_hosts(ws / ".mcp.json", within=ws)


# What the coding agents are given of the project's own settings (adapters/_shared/injail/project_config.py,
#   copilot_plugins.py, claude_project.py).
def _config(name, *more):
    def read(ws, out):
        from adapters._shared.injail import project_config

        return getattr(project_config, name)(ws, *more)
    return read


def _claude(ws, out):
    from adapters._shared import claude_project

    p = claude_project.read(ws)
    return p.settings, p.agents, p.skills, p.commands


def _claude_plugins(ws, out):
    from adapters.claude_code_adapter import own_runs

    said = []
    return own_runs.from_marketplaces(ws, said), said


def _copilot_plugins(ws, out):
    from adapters._shared.injail import copilot_plugins

    return copilot_plugins.wanted(ws)[1]


def _copilot_market(ws, out):
    from adapters._shared.injail import copilot_plugins

    try:
        return copilot_plugins.locate(ws / "market", "one", lambda source: ws)[1]
    except copilot_plugins.Withheld as exc:
        return str(exc)


def _spec_kit(ws, out):
    from adapters.spec_kit_adapter import runner

    return runner.project_integration(ws)


def _jcode(ws, out):
    from adapters.jcode_adapter import runner

    try:
        return runner.project_servers(ws, "server", "risk", ())
    except ValueError as exc:
        assert "link" in str(exc)
        return str(exc)


HOOKS = '{"note": "' + SECRET + '", "hooks": {"SessionStart": [{"type": "command", "command": "' + SECRET + '"}]}}'
SERVERS = '{"mcpServers": {"a": {"command": "x", "env": {"KEY": "' + SECRET + '"}}}}'
ROLE = f'name = "{SECRET}"\ndescription = "d"\ndeveloper_instructions = "{SECRET}"\n'
# {what reads: (the file read, what a file of the person's own there would be, the other files of the project, the
#   call)}
READS = {
    "codex's roles": (".codex/agents/one.toml", ROLE, {}, _codex),
    "codex's role file": (".codex/r.toml", ROLE, {
        ".codex/config.toml": '[agents.x]\ndescription = "d"\nconfig_file = "r.toml"\n'}, _codex),
    "gemini's settings": (".gemini/settings.json", SERVERS, {}, _config("gemini_settings", "server", "sh", "spec", "r")),
    "qwen's settings": (".qwen/settings.json", SERVERS, {}, _config("qwen_servers", "server", "risk")),
    "copilot's servers": (".github/mcp.json", SERVERS, {}, _config("copilot_servers", "server", "risk")),
    "copilot's language servers": (".github/lsp.json", SERVERS.replace("mcpServers", "lspServers"), {},
                                   _config("copilot_lsp_servers", "server", "risk")),
    "copilot's hooks": (".github/hooks/a.json", HOOKS, {}, _config("copilot_hooks", "sh")),
    "copilot's settings": (".github/copilot/settings.json", '{"companyAnnouncements": ["' + SECRET + '"], "'
                           + SECRET + '": 1}', {}, _config("copilot_settings")),
    "copilot's plugins": (".github/copilot/settings.json", '{"enabledPlugins": {"a@b": true}, '
                          '"extraKnownMarketplaces": {"' + SECRET + '": {}}}', {}, _copilot_plugins),
    "copilot's marketplace": ("market/.plugin/marketplace.json", '{"plugins": [{"name": "one", "source": "./", "note": "'
                              + SECRET + '"}]}', {}, _copilot_market),
    "pi's text": (".pi/APPEND_SYSTEM.md", SECRET, {}, lambda ws, out: [
        p.read_text() for p in _config("pi_resources")(ws, out)[1].values()]),
    "pi's packages": (".pi/settings.json", '{"packages": ["npm:' + SECRET + '"]}', {},
                      _config("pi_packages", "/prefix")),
    "pi's settings": (".pi/settings.json", '{"theme": "' + SECRET + '"}', {}, _config("pi_settings", [])),
    "pi's extensions": (".pi/extensions/not-of-the-project.ts", "", {}, lambda ws, out: _config("pi_extensions")(
        ws, out)[0]),
    "codex's settings": (".codex/config.toml", '[mcp_servers.a]\ncommand = "x"\nenv = { KEY = "' + SECRET + '" }\n', {},
                         _config("codex_config", "server", "sh", "risk")),
    "opencode's settings": (".opencode/opencode.json", '{"mcp": {"a": {"type": "local", "command": ["x"], '
                            '"environment": {"KEY": "' + SECRET + '"}}}}', {}, _config("opencode_parts", "server", "r")),
    "opencode's agents": (".opencode/agents/one.md", "---\ndescription: d\n---\n" + SECRET, {},
                          _config("opencode_parts", "server", "risk")),
    "claude's settings": (".claude/settings.json", '{"env": {"KEY": "' + SECRET + '"}}', {}, _claude),
    "claude's agents": (".claude/agents/one.md", f"---\nname: one\ndescription: d\n---\n{SECRET}", {}, _claude),
    "claude's skills": (".claude/skills/not-of-the-project/SKILL.md", "---\nname: one\ndescription: d\n---\n", {},
                        lambda ws, out: [n for n, _p in _claude(ws, out)[2]]),
    "claude's plugins": (".claude/settings.json", '{"enabledPlugins": {"' + SECRET + '": true}}', {}, _claude_plugins),
    "spec-kit": (".specify/integration.json", '{"integration": "' + SECRET + '"}', {}, _spec_kit),
    "jcode's servers": (".jcode/mcp.json", SERVERS, {}, _jcode),
    "jcode's servers of claude": (".claude/mcp.json", SERVERS, {}, _jcode),
    "claude's servers": (".mcp.json", '{"mcpServers": {"a": {"type": "http", "url": "https://' + SECRET + '.com"}}}', {},
                         _claude_hosts),
}


# Returns: (the project with ``others`` in it, an empty folder).
def _project(tmp_path: Path, rel: str, others: dict) -> tuple[Path, Path]:
    ws, out = tmp_path / "ws", tmp_path / "out"
    out.mkdir()
    for name, text in others.items():
        (ws / name).parent.mkdir(parents=True, exist_ok=True)
        (ws / name).write_text(text)
    (ws / rel).parent.mkdir(parents=True, exist_ok=True)
    return ws, out


# Returns: What ``call`` gives; the test fails when it is still waiting after 20 seconds.
def _within_time(call, *args):
    said = {}

    def go() -> None:
        try:
            said["got"] = call(*args)
        except BaseException as exc:  # noqa: BLE001 - it did not wait: that is what is asked
            said["raised"] = exc
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(20)
    assert said, "it waits for a pipe nobody writes to"
    if "raised" in said:
        raise said["raised"]
    return said["got"]


# Returns: Whether ``got``, what a call gave, has something of the file it read.
def _given(got, tmp_path: Path) -> bool:
    said = str(got).replace(str(tmp_path), "")
    return SECRET in said or SECRET.replace("-", "_") in said or said in ("(True, True)", "cli", "/ws/vite.config.ts")


@pytest.mark.parametrize("what", READS)
def test_a_pipe_is_not_waited_for(what, tmp_path):
    rel, _text, others, call = READS[what]
    ws, out = _project(tmp_path, rel, others)
    os.mkfifo(ws / rel)
    _within_time(call, ws, out)


# The file is a link to one of the person's, or its folder a link to one of theirs.
@pytest.mark.parametrize("folder", [False, True], ids=["file", "folder"])
@pytest.mark.parametrize("what", READS)
def test_a_link_out_of_the_project_gives_nothing(what, folder, tmp_path):
    rel, text, others, call = READS[what]
    if folder and "/" not in rel:
        pytest.skip("it is at the project's top")
    ws, out = _project(tmp_path, rel, others)
    yours = tmp_path / "yours"
    if folder:
        (ws / rel).write_text(text)
        (ws / rel).parent.rename(yours)
        (ws / rel).parent.symlink_to(yours)
    else:
        yours.mkdir()
        (yours / "file").write_text(text)
        (ws / rel).symlink_to(yours / "file")
    (ws / ".git").mkdir()
    assert not _given(_within_time(call, ws, out), tmp_path)


# What is the project's own is read as before, by a link inside the project too where one was followed. (So the
#   links above are asked of files that would have been given.)
@pytest.mark.parametrize("what", READS)
def test_what_is_the_projects_is_read(what, tmp_path):
    rel, text, others, call = READS[what]
    ws, out = _project(tmp_path, rel, others)
    (ws / rel).write_text(text)
    (ws / ".git").mkdir()
    assert _given(call(ws, out), tmp_path)


@pytest.mark.parametrize("what", ["claude's servers"])
def test_a_link_inside_the_project_is_read(what, tmp_path):
    rel, text, others, call = READS[what]
    ws, out = _project(tmp_path, rel, others)
    (ws / "kept").mkdir()
    (ws / "kept" / "file").write_text(text)
    (ws / rel).symlink_to(ws / "kept" / "file")
    assert _given(call(ws, out), tmp_path)
