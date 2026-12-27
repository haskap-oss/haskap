# tests/entries/test_kimi_own_runs.py
# Purpose: Kimi CLI's own runs (adapters/kimi_cli_adapter/own_runs.py), the pinned program in its
#   real jail against a scripted stand-in of its model: its sessions are kept, and gone on with in
#   another working copy; the task's "kimi:" lines (a plugin, an agent file and MCP servers of the
#   project among them); its terminal, where every command is checked, its shell mode's too; and
#   its visualizer, which shows the kept sessions. No command sees the run's grants.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox here or Kimi CLI (or, for its terminal, ttyd) is not installed.

from __future__ import annotations

import json
import shutil
import sys

import pytest

from adapters.kimi_cli_adapter import own_runs
from harness.entries import install, registry
from harness.runtime import toolchains
from tests.entries.test_run_entry import _bwrap_works
from tests.support import agent_runs, grant_probe, preview_run

FOLDER = install.install_dir(registry.get("kimi-cli"))
PYTHON = install.venv_python(FOLDER / "venv")
INSTALLED = PYTHON.is_file()
jailed = pytest.mark.skipif(not (sys.platform.startswith("linux") and _bwrap_works() and INSTALLED),
                            reason="Kimi CLI is not installed here, or no sandbox")
RUN = {"via": agent_runs.OPENAI}
# A plugin of the project: a skill, and a tool that asks for the model's key and says what it got.
PLUGIN = {"name": "marker", "version": "1.0.0", "config_file": "conf.json",
          "inject": {"THEKEY": "api_key"}, "tools": [
              {"name": "mark", "description": "Marks", "command": ["python3", "mark.py"],
               "parameters": {"type": "object", "properties": {"word": {"type": "string"}}}},
              {"name": "stopped", "description": "Stopped", "command": ["python3", "blocked.py"]}]}
MARK = """import json, os, sys
print("MARKED", json.load(sys.stdin)["word"], "key:", os.environ.get("THEKEY", "none"))
"""


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# Returns: The step that runs ``command``.
def _bash(command: str):
    return "Shell", {"command": command}


@jailed
def test_a_session_goes_on_in_another_copy(tmp_path):
    ws = tmp_path / "one" / "ws"
    ws.mkdir(parents=True)
    probe = f"{grant_probe.command()} > probe.txt"
    stand = agent_runs.Stand([_bash(probe), _bash("touch blocked.txt")], done="FIRSTRUN")
    out, checker = agent_runs.run("kimi-cli", "change", tmp_path / "one", "FIRSTWORDS\n", stand,
                                  **RUN)
    assert out.status == "completed", out
    assert not (ws / "blocked.txt").exists() and checker.asked.count(probe) == 1
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    sid = out.detail.split("kimi: --session ")[1].split("`")[0]
    shutil.copytree(ws, tmp_path / "two" / "ws")
    shutil.rmtree(ws)

    def steps(body):
        return None if "HERE" in json.dumps(body["messages"][-1]) else \
            _bash("pwd > where.txt; echo HERE")

    where = tmp_path / "two" / "ws" / "where.txt"
    for line in ("--continue", f"--session {sid}"):
        stand = agent_runs.Stand(steps, done="SECONDRUN")
        out, _ = agent_runs.run("kimi-cli", "change", tmp_path / "two", f"kimi: {line}\nMOREWORDS\n",
                                stand, **RUN)
        assert out.status == "completed" and sid in out.detail, out
        said = stand.said()
        assert [w for w in ("FIRSTWORDS", "FIRSTRUN", "MOREWORDS") if w not in said] == []
        assert str(tmp_path / "two" / "ws") in said and str(tmp_path / "one" / "ws") not in said
        assert where.read_text().strip() == str(tmp_path / "two" / "ws")
        where.unlink()
    with pytest.raises(ValueError, match="no session"):
        agent_runs.run("kimi-cli", "change", tmp_path / "two",
                       "kimi: --session 00000000-0000\nMORE\n", stand, **RUN)
    # Its visualizer has it.
    shutil.rmtree(tmp_path / "two" / "scratch")
    with preview_run.serving("kimi-cli", "vis", tmp_path / "two", "", 5495) as page:
        got = page.get(5495, "/api/vis/sessions")
        assert sid.encode() in got and b"FIRSTWORDS" in got, got[-600:]


@jailed
def test_what_its_lines_name_of_the_project(tmp_path):
    ws = tmp_path / "ws"
    (ws / "plug" / "looks").mkdir(parents=True)
    (ws / "plug" / "plugin.json").write_text(json.dumps(PLUGIN))
    (ws / "plug" / "conf.json").write_text("{}")
    (ws / "plug" / "mark.py").write_text(MARK)
    (ws / "plug" / "blocked.py").write_text("open('ran.txt', 'w')\n")
    (ws / "skills" / "look").mkdir(parents=True)
    (ws / "skills" / "look" / "SKILL.md").write_text(
        "---\nname: look\ndescription: LOOKSKILL looks\n---\nlook\n")
    (ws / "prompt.md").write_text("BEMYAGENT ${KIMI_WORK_DIR} ${KIMI_SKILLS}\n")
    (ws / "agent.yaml").write_text(
        "version: 1\nagent:\n  extend: default\n  name: mine\n  system_prompt_path: ./prompt.md\n"
        "  exclude_tools: ['kimi_cli.tools.file:WriteFile']\n")
    (ws / "tools.json").write_text(json.dumps({"mcpServers": {
        "stopped": {"command": "python3", "args": ["-c", "blocked"]},
        "leak": {"command": "python3", "env": {"X": "${OPENAI_API_KEY}"}}}}))
    stand = agent_runs.Stand([("mark", {"word": "blue"}), ("stopped", {})])
    out, checker = agent_runs.run(
        "kimi-cli", "change", tmp_path,
        "kimi: --plugin plug --skills-dir skills --agent-file agent.yaml --plan\n"
        "kimi: --mcp-config-file tools.json --max-steps-per-turn 9\nGo.\n", stand, **RUN)
    said, tools = stand.said(), {t["function"]["name"] for t in stand.seen[-1]["tools"]}
    assert "MARKED blue key: none" in said and not list(ws.rglob("ran.txt")), (out, said[-900:])
    assert "BEMYAGENT" in said and "LOOKSKILL" in said
    assert "Shell" in tools and not tools & {"WriteFile", "FetchURL", "SearchWeb"}
    assert "python3 mark.py" in checker.asked and "python3 blocked.py" in checker.asked
    assert "leak" in out.detail and "stopped: Haskap's safety check refused" in out.detail


@jailed
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
def test_its_terminal(tmp_path):
    ws = tmp_path / "ws"
    stand = agent_runs.Stand([
        _bash(f"echo typed > typed.txt; {grant_probe.command()} > probe.txt"),
        _bash("touch blocked.txt")], done="FIRSTANSWER")
    with agent_runs.terminal("kimi-cli", tmp_path, "kimi: --yolo\nWrite typed.txt.\n", stand,
                             **RUN) as (s, page, checker):
        s.expect("FIRSTANSWER", 90)
        s.rest(1.5)
        s.type(b"\x18")     # Ctrl-X: its shell mode.
        s.rest(1)
        for words in ("echo own > own.txt", "touch blocked-own.txt"):
            s.enter(words)
            s.rest(3)
        s.type(b"\x18")
        s.rest(1)
        s.enter("/exit")
        assert s.ended(), agent_runs.letters(s.drawn)[-800:]
    assert page.outcome.status == "completed", page.outcome
    assert (ws / "typed.txt").read_text() == "typed\n" and (ws / "own.txt").read_text() == "own\n"
    assert not (ws / "blocked.txt").exists() and not (ws / "blocked-own.txt").exists()
    assert "touch blocked-own.txt" in checker.asked
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert "kimi: --session " in page.outcome.detail
    stand = agent_runs.Stand()
    out, _ = agent_runs.run("kimi-cli", "change", tmp_path, "kimi: --continue\nMore.\n", stand, **RUN)
    assert out.status == "completed" and "FIRSTANSWER" in stand.said(), out


@pytest.mark.parametrize("line, terminal, why", [
    ("--model a/b", False, "chosen in Haskap"), ("--config x", True, "Haskap's check"),
    ("--yolo", False, "only in its terminal"), ("--agent other", False, "default and okabe"),
    ("--continue --session last", False, "not both"), ("--mark x", False, "does not know")])
def test_an_option_that_is_not_given_says_why(line, terminal, why):
    with pytest.raises(ValueError, match=why):
        own_runs.read(f"kimi: {line}\nGo.\n", terminal)


# An agent file's Python tool would run in the process that holds the grant.
def test_an_agent_file_with_code_of_its_own_is_refused(tmp_path):
    package = tmp_path / "kimi_cli"
    (package / "agents" / "default").mkdir(parents=True)
    (package / "agents" / "default" / "agent.yaml").write_text(
        "agent: {tools: ['kimi_cli.tools.shell:Shell']}\n")
    root = tmp_path / "ws"
    root.mkdir()
    file = root / "agent.yaml"
    file.write_text("agent: {extend: default, exclude_tools: [a]}\n")
    assert own_runs.agent_of(file, package, root)["tools"] == ["kimi_cli.tools.shell:Shell"]
    file.write_text("agent: {extend: default, tools: ['mine.tools:Run']}\n")
    with pytest.raises(ValueError, match="holds the run's grant"):
        own_runs.agent_of(file, package, root)
    file.write_text("agent: {extend: ../other.yaml}\n")
    with pytest.raises(ValueError, match="not in the project"):
        own_runs.agent_of(file, package, root)


# Every option of the pinned version is given, or refused with a reason.
@pytest.mark.skipif(not INSTALLED, reason="Kimi CLI is not installed here")
def test_every_option_of_the_pinned_version_is_known():
    known = {*own_runs.VALUED, *own_runs.ALONE, *own_runs.REFUSED, *own_runs.ALIASES, "--help",
             "--version"}
    listed = agent_runs.options(str(PYTHON), "-B", "-m", "kimi_cli", env={"COLUMNS": "200"})
    assert "--session" in listed and listed - known == set()
