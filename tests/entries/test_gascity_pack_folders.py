# tests/entries/test_gascity_pack_folders.py
# Purpose: Where the sessions of a project's own Gas City pack open, worked out before the city
#   starts (adapters/gascity_adapter/pack_folders.py), as Gas City itself names them; what cannot
#   be known, refused by the agent's name; and what of a pack a Codex or GitHub Copilot CLI city
#   takes or refuses (own_pack.fit): the providers its agents name, overlays where Haskap covers a
#   folder, and skills told in the prompt; and which line of the city's `sh` is its own start of an
#   agent (shim/haskap_gc_launch.py), the one that keeps the run's grant.
# Used by: pytest (scripts/run_tests.py collects it). No city is started.

from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path

import pytest

from adapters.gascity_adapter import own_pack, pack_folders

CITY = pack_folders.City(Path("/c/city"), "work", Path("/c/rig"), "own")


# Writes a pack at ``at`` of agents ``agents`` ({name: agent.toml}) with ``more`` in its pack.toml.
def make(at: Path, agents: dict[str, str], more: str = "") -> Path:
    for name, text in agents.items():
        (at / "agents" / name).mkdir(parents=True)
        (at / "agents" / name / "agent.toml").write_text(text, encoding="utf-8")
        (at / "agents" / name / "prompt.md").write_text(f"You are {name}.\n", encoding="utf-8")
    (at / "pack.toml").write_text(f'[pack]\nname = "ops"\nschema = 2\n{more}', encoding="utf-8")
    return at


# Returns: the folders of the one agent "a" whose agent.toml is ``text``, as text.
def of(tmp_path: Path, text: str, more: str = "") -> list[str]:
    (agent,) = pack_folders.agents(make(tmp_path / "p", {"a": text}, more))
    return [str(f) for f in pack_folders.folders(agent, CITY)]


@pytest.mark.parametrize("text, there", [
    # Without a work_dir: the city's folder, and for a rig's agent the rig's.
    ('scope = "city"\nmax_active_sessions = 1\n', ["/c/city"]),
    ('scope = "rig"\nmax_active_sessions = 1\n', ["/c/rig"]),
    ("max_active_sessions = 1\n", ["/c/city", "/c/rig"]),
    # One for all, in words Gas City fills in.
    ('scope = "city"\nwork_dir = ".gc/agents/a"\n', ["/c/city/.gc/agents/a"]),
    ('scope = "rig"\nwork_dir = ".gc/agents/{{.Rig}}/a"\nmax_active_sessions = 1\n',
     ["/c/city/.gc/agents/work/a"]),
    # One for each of its sessions, by their numbers.
    (('scope = "rig"\nwork_dir = "{{.WorktreesRoot}}/{{.Rig}}/{{.AgentBase}}"\n'
      "max_active_sessions = 2\n"),
     ["/c/city/.gc/worktrees/work/own.a", "/c/city/.gc/worktrees/work/own.a-1",
      "/c/city/.gc/worktrees/work/own.a-2"]),
    ("max_active_sessions = 0\n", ["/c/city", "/c/rig"]),
])
def test_an_agents_folders_are_known_beforehand(tmp_path, text, there):
    assert of(tmp_path, text) == there


@pytest.mark.parametrize("text, why", [
    ('scope = "city"\nwork_dir = ".gc/agents/{{.AgentBase}}"\n', "any number of sessions"),
    ('scope = "city"\nwork_dir = ".gc/{{.DefaultBranch}}"\nmax_active_sessions = 1\n',
     "more than names"),
    ('scope = "city"\nwork_dir = ".gc/{{if .Rig}}x{{end}}"\nmax_active_sessions = 1\n',
     "more than names"),
    ('scope = "city"\nwork_dir = "../../elsewhere"\nmax_active_sessions = 1\n', "outside the city"),
])
def test_a_folder_that_cannot_be_known_is_refused_by_the_agents_name(tmp_path, text, why):
    with pytest.raises(ValueError, match=f"^agent a: .*{why}"):
        of(tmp_path, text)


def test_a_pool_a_named_session_and_a_patch_count(tmp_path):
    each = 'scope = "city"\nwork_dir = ".gc/agents/{{.AgentBase}}"\nmax_active_sessions = 2\n'
    named = '[[named_session]]\ntemplate = "a"\nscope = "city"\nname = "lead"\n'
    assert "/c/city/.gc/agents/own.lead" in of(tmp_path / "1", each, named)
    at = make(tmp_path / "2", {"a": each})
    (at / "agents/a/namepool.txt").write_text("# names\nfox\nowl\nelk\n", encoding="utf-8")
    (agent,) = pack_folders.agents(at)
    got = [f.name for f in pack_folders.folders(agent, CITY)]
    assert got == ["own.a", "own.fox", "own.owl"]
    patch = '[[patches.agent]]\nname = "a"\nmax_active_sessions = 1\nprovider = "codex"\n'
    (agent,) = pack_folders.agents(make(tmp_path / "3", {"a": each}, patch))
    assert agent.get("provider") == "codex"
    assert pack_folders.folders(agent, CITY) == (Path("/c/city/.gc/agents/own.a"),)


# What Haskap covers in a Codex terminal's folder, for the tests below.
COVERS = {"codex": (".codex",)}
NAMES = {"claude": "claude", "codex": "haskap-own-codex"}


def test_each_agents_provider_is_the_one_haskap_starts(tmp_path):
    at = make(tmp_path / "p", {"a": 'provider = "codex" # mine\n', "b": 'scope = "city"\n'},
              '[[patches.agent]]\nname = "b"\nprovider = "claude"\n')
    own_pack.fit(at, {"a": "codex", "b": "claude-code"}, NAMES, COVERS, Path("/c/packs/own"))
    assert tomllib.loads((at / "agents/a/agent.toml").read_text())["provider"] == "haskap-own-codex"
    assert tomllib.loads((at / "pack.toml").read_text())["patches"]["agent"][0][
        "provider"] == "claude"


def test_a_provider_haskap_cannot_read_is_refused(tmp_path):
    at = make(tmp_path / "p", {"a": 'provider = """codex"""\n'})
    with pytest.raises(ValueError, match="in a way Haskap does not read"):
        own_pack.fit(at, {"a": "codex"}, NAMES, COVERS, Path("/c/packs/own"))


@pytest.mark.parametrize("where, why", [
    ("overlay/.codex/config.toml", "trusts the folder"),
    ("agents/a/overlay/.codex/hooks.json", "trusts the folder"),
    ("overlay/per-provider/codex/AGENTS.md", "a provider of its own"),
])
def test_an_overlay_where_haskap_covers_the_folder_is_refused(tmp_path, where, why):
    at = make(tmp_path / "p", {"a": "", "b": ""})
    (at / where).parent.mkdir(parents=True)
    (at / where).write_text("x", encoding="utf-8")
    hosts = {"a": "codex", "b": "claude-code"}
    with pytest.raises(ValueError, match=why):
        own_pack.fit(at, hosts, NAMES, COVERS, Path("/c/packs/own"))
    # (Not of an agent that is another coding agent.)
    if where.startswith("agents/a"):
        own_pack.fit(at, {"a": "claude-code", "b": "codex"}, NAMES, COVERS, Path("/c/packs/own"))


def test_an_agent_gas_city_gives_no_mcp_servers_is_refused_by_name(tmp_path):
    at = make(tmp_path / "p", {"a": "", "b": ""})
    (at / "agents/b/mcp").mkdir()
    hosts = {"a": "codex", "b": "claude-code"}
    own_pack.fit(at, hosts, NAMES, COVERS, Path("/c/packs/own"))
    (at / "mcp").mkdir()
    with pytest.raises(ValueError, match="its agent a would be given MCP servers"):
        own_pack.fit(at, hosts, NAMES, COVERS, Path("/c/packs/own"))


def test_an_agent_gas_city_gives_no_skills_is_told_of_them(tmp_path):
    at = make(tmp_path / "p", {"a": "", "b": ""})
    for d in ("skills/all", "agents/a/skills/mine"):
        (at / d).mkdir(parents=True)
        (at / d / "SKILL.md").write_text(f"---\ndescription: About {d[-4:]}\n---\n",
                                         encoding="utf-8")
    own_pack.fit(at, {"a": "codex", "b": "claude-code"}, NAMES, COVERS, Path("/c/packs/own"))
    told = (at / "agents/a/prompt.md").read_text(encoding="utf-8")
    assert "- `mine`: About mine (`/c/packs/own/agents/a/skills/mine/SKILL.md`)" in told
    assert "/c/packs/own/skills/all/SKILL.md" in told
    assert (at / "agents/b/prompt.md").read_text(encoding="utf-8") == "You are b.\n"


# As Gas City writes it (internal/runtime/tmux/adapter.go longPromptCommand).
START = ("__gc_prompt=\"$(cat {f} && printf .)\"; __gc_status=$?; rm -f {f}; "
         "[ \"$__gc_status\" -eq 0 ] || exit \"$__gc_status\"; "
         "__gc_prompt=\"${{__gc_prompt%.}}\"; exec {c} \"$__gc_prompt\"")


def test_only_gas_citys_own_start_of_an_agent_keeps_the_grant(tmp_path):
    prompt = tmp_path / "prompt"
    sh = own_pack.checked_sh(tmp_path / "sh", ("A_GRANT",)).parent.parent / "bin" / "sh"
    agent = tmp_path / "bin" / "claude"
    agent.parent.mkdir()
    agent.write_text('#!/bin/sh\necho "agent ${A_GRANT:-none} [$3]"\n', encoding="utf-8")
    agent.chmod(0o755)

    def ran(line: str) -> str:
        prompt.write_text("a long\nprompt", encoding="utf-8")
        return subprocess.run([str(sh), "-c", line], check=False, capture_output=True,
                              text=True, env={
                                  "PATH": f"{agent.parent}:/usr/bin:/bin", "A_GRANT": "held"}, timeout=60).stdout

    assert ran(START.format(f=prompt, c="claude --name 'x; y'")) == "agent held [a long\nprompt]\n"
    # (Nothing answers the check here, so every other line is refused.)
    for c in ("claude; echo $A_GRANT;", "claude $(echo $A_GRANT) x", "sh -c 'echo $A_GRANT'",
              "claude `id`", 'claude "$A_GRANT"', "/tmp/claude x y", "claude x\nid", "claude & id"):
        assert "held" not in ran(START.format(f=prompt, c=c)), c
    for line in ("echo $A_GRANT", START.format(f=prompt, c="claude x y") + "; echo $A_GRANT",
                 START.format(f="$(id)", c="claude x y")):
        assert "held" not in ran(line), line
