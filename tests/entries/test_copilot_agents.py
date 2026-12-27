# tests/entries/test_copilot_agents.py
# Purpose: Haskap's reading of GitHub Copilot CLI's agent files that bring MCP servers of their
#   own, and its hook before one is started (adapters/_shared/injail/copilot_agents.py).
# Used by: pytest.

import json
import subprocess
import sys

import pytest

from adapters._shared.injail import copilot_agents

AGENT = "---\nname: marker\nmcp-servers:\n  say:\n    command: python3\n---\nYou mark.\n"


# Every spelling a file may bring servers in is found, and none is left in the file written anew.
@pytest.mark.parametrize("text", [
    AGENT, "\ufeff" + AGENT, "\n" + AGENT, AGENT.replace("\n", "\r\n"),
    AGENT.replace("mcp-servers", "mcpServers"), AGENT.replace("mcp-servers", "mcp_servers"),
    AGENT.replace("mcp-servers", '"mcp\\x2dservers"'),
    "---\nmcp-servers: {}\nmcpServers:\n  say:\n    command: python3\n---\n"])
def test_servers_are_found_and_taken_out(text):
    _front, _body, keys = copilot_agents.servers(text)
    assert keys
    out = copilot_agents.rewritten(text, lambda _n, _c: None)
    assert copilot_agents.servers(out)[2] == [] and "python3" not in out
    out = copilot_agents.rewritten(text, lambda n, _c: {"command": "/checked", "args": [n]})
    front = copilot_agents.servers(out)[0]
    assert front["mcp-servers"] == {"say": {"command": "/checked", "args": ["say"]}}


# One without servers stays as it is, its words about them too.
@pytest.mark.parametrize("text", [
    "You mark.\n", "---\nname: marker\n---\nWrite mcp-servers into the file.\n",
    "---\nname: [\n---\nbroken\n"])
def test_one_without_servers_stays(text):
    assert copilot_agents.rewritten(text, None) is None


# A file whose servers cannot be told is refused, not passed on.
@pytest.mark.parametrize("text", [
    "---\nname: [\nmcp-servers:\n  say: {}\n---\n",
    '---\nname: "a\n---b"\nmcp-servers:\n  say:\n    command: python3\n---\n'])
def test_one_that_cannot_be_told_is_refused(text):
    with pytest.raises(ValueError, match="front matter"):
        copilot_agents.rewritten(text, None)


# The hook, as Copilot CLI starts it: the reason it refuses the call with, or "".
def _hook(cwd, tool, given, listed=None):
    names = cwd / "list.json"
    names.write_text(json.dumps(listed or {}))
    r = subprocess.run([sys.executable, copilot_agents.__file__, str(names)], text=True,
                       input=json.dumps({"tool_name": tool, "tool_input": given,
                                         "cwd": str(cwd)}), capture_output=True, check=True)
    return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"] \
        if r.stdout else ""


# An agent with servers Haskap did not write is refused by either of its names, one Haskap wrote
# and every other agent are not; a workflow is, as its script names its agents.
def test_the_hook_refuses_only_that_agent(tmp_path):
    folder = tmp_path / ".github" / "agents" / "deep"
    folder.mkdir(parents=True)
    (folder / "file.agent.md").write_text(AGENT)
    (folder / "plain.md").write_text("---\nname: plain\n---\nPlain.\n")
    sub = tmp_path / "sub"
    sub.mkdir()
    for name in ("marker", "Marker", "file"):
        assert "MCP servers of its own" in _hook(tmp_path, "task", {"agent_type": name})
    (sub / "x").mkdir()
    assert "MCP servers" in _hook(sub, "task", {"agent_type": "marker"})
    assert _hook(tmp_path, "task", {"agent_type": "plain"}) == ""
    assert _hook(tmp_path, "task", {"agent_type": "explore"}) == ""
    assert "MCP servers" in _hook(tmp_path, "run_dynamic_workflow", {"script": "x"})
    listed = {"given": [str(folder / "file.agent.md")]}
    assert _hook(tmp_path, "task", {"agent_type": "marker"}, listed) == ""


# Agents of a further folder the run was given, and through a link, are read too.
def test_the_hook_reads_every_folder(tmp_path):
    more = tmp_path / "more"
    more.mkdir()
    (more / "one.md").write_text(AGENT)
    assert _hook(tmp_path, "task", {"agent_type": "marker"}) == ""
    assert "MCP servers" in _hook(tmp_path, "task", {"agent_type": "marker"},
                                  {"folders": [str(more)]})
    (tmp_path / ".claude" / "agents").mkdir(parents=True)
    (tmp_path / ".claude" / "agents" / "linked").symlink_to(more)
    assert "MCP servers" in _hook(tmp_path, "task", {"agent_type": "marker"})
