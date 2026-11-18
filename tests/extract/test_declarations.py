# tests/extract/test_declarations.py
# Purpose: The declaration readers as pure parsers: mini-swe-agent's YAML config (read from
#   its pinned source, merged as its -c specs merge), a Claude Code agent file, an OpenCode
#   agent file and a Codex agent role file (fixtures under tests/extract/fixtures/project),
#   and that each refuses what its project would refuse.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path

import pytest

from harness.extract import declarations as d
from harness.paths import harness_root

PROJECT = Path(__file__).parent / "fixtures" / "project"
MINI = harness_root() / "catalog_upstream" / "mini-swe-agent" / "src" / "minisweagent" / "config"


def test_mini_swe_agent_config_from_its_pinned_source():
    decl = d.read_mini_swe_agent(MINI / "mini.yaml")
    assert decl.format == "mini-swe-agent-yaml"
    assert decl.system_prompt == "You are a helpful assistant that can interact with a computer.\n"
    assert "{{task}}" in decl.templates["instance_template"]
    assert "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in decl.templates["instance_template"]
    assert "output.returncode" in decl.templates["observation_template"]
    assert "finish_reason" in decl.templates["format_error_template"]
    assert decl.model_settings == {"drop_params": True}
    assert decl.settings["agent"] == {"step_limit": 0, "cost_limit": 3.0, "mode": "confirm"}
    assert decl.settings["environment"]["env"]["PAGER"] == "cat"


def test_mini_swe_agent_specs_merge_as_its_command_line_merges():
    config = d.mini_swe_agent_config(
        ["mini.yaml", "agent.mode=yolo", "agent.cost_limit=0", "environment.env.X=\"1\"",
         "model.model_kwargs.temperature=0.5"], MINI)
    assert config["agent"]["mode"] == "yolo"
    assert config["agent"]["cost_limit"] == 0
    assert config["environment"]["env"] == {"PAGER": "cat", "MANPAGER": "cat", "LESS": "-R",
                                             "PIP_PROGRESS_BAR": "off", "TQDM_DISABLE": "1",
                                             "X": "1"}
    assert config["model"]["model_kwargs"] == {"drop_params": True, "temperature": 0.5}
    assert d.key_value_spec("a.b=text") == {"a": {"b": "text"}}
    with pytest.raises(d.DeclarationError):
        d.key_value_spec("a..b=1")
    with pytest.raises(d.DeclarationError):
        d.mini_swe_agent_config(["no-such-config"], MINI)


def test_a_claude_code_agent_file():
    decl = d.read(PROJECT / ".claude" / "agents" / "reviewer.md")
    assert decl.format == "claude-code-md"
    assert decl.name == "reviewer"
    assert decl.description.startswith("Reviews a change")
    assert decl.tools == ("Read", "Grep", "Glob", "Bash")
    assert decl.tools_denied == ("Write",)
    assert decl.model == "sonnet"
    assert decl.system_prompt.startswith("You are a careful code reviewer.")
    assert decl.system_prompt.endswith("report problems by file and line.")
    assert decl.settings == {"color": "blue"}


def test_an_opencode_agent_file():
    decl = d.read(PROJECT / ".opencode" / "agent" / "docs-writer.md")
    assert decl.format == "opencode-md"
    assert decl.name == "docs-writer"  # from its file name
    assert decl.role == "subagent"
    assert decl.model == "anthropic/claude-sonnet-4-5"
    assert decl.model_settings == {"temperature": 0.2}
    assert decl.tools == ("edit", "write")
    assert decl.tools_denied == ("bash",)
    assert decl.settings == {"permission": {"edit": "ask"}}
    assert decl.system_prompt == "You are a technical writer. Write clear, short documentation."


def test_a_codex_agent_role_file():
    decl = d.read(PROJECT / ".codex" / "agents" / "security-audit.toml")
    assert decl.format == "codex-toml"
    assert decl.name == "security-audit"
    assert decl.description == "Audits a change for security problems"
    assert decl.model == "gpt-5.1-codex"
    assert decl.model_settings == {"model_reasoning_effort": "high"}
    assert decl.system_prompt.startswith("Look for injection")
    assert decl.settings == {"sandbox_mode": "read-only",
                             "nickname_candidates": ["Sentinel", "Warden"]}
    # The name falls back to the file's, as Codex's loader does.
    named = d.read_codex_agent(Path("x/.codex/agents/fallback.toml"),
                               'description = "d"\ndeveloper_instructions = "do it"\n')
    assert named.name == "fallback"


@pytest.mark.parametrize("reader,path,text,why", [
    (d.read_claude_code_agent, ".claude/agents/a.md", "no frontmatter", "no YAML frontmatter"),
    (d.read_claude_code_agent, ".claude/agents/a.md", "---\nname: a\n---\nbody\n",
     "name and a description"),
    (d.read_claude_code_agent, ".claude/agents/a.md", "---\nname: a\ndescription: b\n---\n",
     "no system prompt"),
    (d.read_claude_code_agent, ".claude/agents/a.md", "---\n- a list\n---\nbody\n",
     "not a mapping"),
    (d.read_opencode_agent, ".opencode/agent/a.md", "---\nmode: primary\n---\nbody\n",
     "needs a description"),
    (d.read_opencode_agent, ".opencode/agent/a.md",
     "---\ndescription: d\nmode: boss\n---\nbody\n", "mode must be"),
    (d.read_opencode_agent, ".opencode/agent/a.md",
     "---\ndescription: d\ntools: [bash]\n---\nbody\n", "tools must map"),
    (d.read_codex_agent, ".codex/agents/a.toml", 'description = "d"\n',
     "must define developer_instructions"),
    (d.read_codex_agent, ".codex/agents/a.toml",
     'description = "  "\ndeveloper_instructions = "x"\n', "needs a description"),
    (d.read_codex_agent, ".codex/agents/a.toml", "not = = toml", "not TOML"),
])
def test_what_each_project_would_refuse_is_refused(reader, path, text, why):
    with pytest.raises(d.DeclarationError, match=why):
        reader(Path(path), text)


def test_a_file_no_reader_knows_is_refused(tmp_path):
    with pytest.raises(d.DeclarationError, match="no reader"):
        d.read(tmp_path / "agent.txt")
