# tests/entries/test_devops_skills_pack.py
# Purpose: Cloud and DevOps Skills given whole (adapters/devops_skills_adapter): all 91 plugins with
#   every agent and command sound, its two policy plugins' hooks only in a project that holds their
#   policy or key, its npx and uv shims' lines; and, jailed on Codex and OpenCode against a
#   scripted model, its Cedar policy refusing a command, a signed receipt written and verified,
#   and plugin-eval scoring one of its skills, its judge on the pinned Claude Code.
# Used by: pytest. The jailed tests are skipped where the pack, its host or the sandbox is missing.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from adapters._shared import skills
from adapters._shared.injail import nested_claude, plugin_hooks
from adapters.devops_skills_adapter.shim import uv
from harness.entries import packs, registry
from harness.runtime import toolchains
from tests.support import pack_run

ID = "devops-skills"
SHIM = Path(uv.__file__).parent
POLICY = ('permit(principal, action, resource);\n'
          'forbid(principal, action == Action::"MCP::Tool::call", resource == Tool::"Bash");\n')


def _entry():
    return registry.get(ID)


def test_every_plugin_is_given_whole_and_sound():
    e = _entry()
    if e.source_refusal():
        pytest.skip("its source is not here")
    folders = {f"plugins/{d.name}" for d in (e.source_dir / "plugins").iterdir() if d.is_dir()}
    assert set(e.manifest.pack.plugins) == folders and len(folders) == 91
    assert packs.plugin_problems(e) == []
    made = packs.pack_plugins(e)
    assert sum(len(p.agent_files) for p in made) == 199
    assert sum(len(packs.plugin_commands(p.commands)) for p in made if p.commands) == 103
    assert {p.name for p in made if p.hooks} == {"protect-mcp", "review-agent-governance"}


def test_its_policy_hooks_need_a_policy_or_a_key(tmp_path):
    if _entry().source_refusal():
        pytest.skip("its source is not here")
    got = skills.plugin_hooks(ID, tmp_path, Path(plugin_hooks.__file__).parent)
    assert set(got.events) == {"PreToolUse", "PostToolUse"}
    assert _entry().manifest.pack.hooks_when["protect-mcp"] == ("protect.cedar", "protect-mcp.key")


@pytest.mark.parametrize("line,want", [
    ("run plugin-eval score x --depth quick", ["score", "x", "--depth", "quick"]),
    ("run --extra llm plugin-eval certify x", ["certify", "x"]),
    ("run --project=. -q plugin-eval compare a b", ["compare", "a", "b"]),
    ("run pytest", None), ("pip install x", None), ("sync", None)])
def test_uv_runs_only_plugin_eval(line, want):
    assert uv.of_uv(line.split()) == want


# What npx does with a line: the program it starts, from a stand-in installation.
def test_npx_runs_the_pinned_copies_only_at_their_versions(tmp_path):
    node = toolchains.node()
    if node is None:
        pytest.skip("Node is not installed")
    for rel in ("protect-mcp/dist/cli.js", "@veritasacta/verify/cli.js"):
        f = tmp_path / "node-packages" / "node_modules" / rel
        f.parent.mkdir(parents=True)
        f.write_text(f"console.log(JSON.stringify(['{rel}', ...process.argv.slice(2)]))\n")

    def npx(*args):
        r = subprocess.run([node["bin"] / "node", SHIM / "npx.mjs", *args], capture_output=True,
                           text=True, timeout=60, check=False, env={
                               "DEVOPS_SKILLS_INSTALL": str(tmp_path), "npm_config_offline": "true",
                               "HOME": str(tmp_path)})
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.startswith("[") else None

    assert npx("--yes", "protect-mcp@0.32.4", "sign", "--tool", "x") == [
        "protect-mcp/dist/cli.js", "sign", "--tool", "x"]
    assert npx("@veritasacta/verify@0.11.1", "--replay-chain", "a") == [
        "@veritasacta/verify/cli.js", "--replay-chain", "a"]
    assert npx("-p", "@veritasacta/verify", "verify-artifact", "a") == [
        "@veritasacta/verify/cli.js", "a"]
    assert npx("--yes", "protect-mcp@9.9.9", "sign") is None
    assert npx("left-pad") is None


def test_the_nested_claude_code_takes_what_the_agent_sdk_passes():
    args, why = nested_claude._args(["--output-format", "stream-json", "--verbose",
                                     "--system-prompt=", "--model=claude-sonnet-5",
                                     "--input-format", "stream-json"])
    assert why == "" and args[0] == "-p" and "--model=claude-sonnet-5" in args
    assert nested_claude._args(["--mcp-config", "x", "-p"])[1]


# On Codex: the project's policy forbids commands, so its shell is refused by the hook, and once the
# project has a key instead, a command's receipt is signed and its chain verified.
@pytest.mark.skipif(not pack_run.ready(ID), reason="the pack, Codex or bubblewrap is missing")
def test_jailed_its_cedar_policy_refuses_and_its_receipts_verify(tmp_path, monkeypatch):
    said, ws, outcome, _ = pack_run.commands(
        tmp_path / "a", monkeypatch, ID, "build", ["touch made.txt; echo RAN"],
        files={"protect.cedar": POLICY})
    assert not (ws / "made.txt").exists(), (outcome, said)
    assert "cedar_deny" in said[0], said
    # (Its key is made before the run, as a person who signs their receipts has one.)
    said, ws, outcome, _ = pack_run.commands(
        tmp_path / "b", monkeypatch, ID, "build",
        [("d=$(mktemp -d) && npx protect-mcp@0.32.4 init --dir \"$d\" >/dev/null && "
         "cp \"$d/keys/gateway.json\" ./protect-mcp.key && echo MADE"), "echo hello",
         ("PUB=$(node -p 'JSON.parse(fs.readFileSync(\"protect-mcp.key\")).publicKey') && "
         "npx @veritasacta/verify@0.11.1 --replay-chain ./receipts/receipts.jsonl --key \"$PUB\"; "
         "echo EXIT $?; cat receipts/receipts.jsonl")],
        files={"README.md": "x\n"})
    assert "MADE" in said[0] and "EXIT 0" in said[2] and "Bash" in said[2], (outcome, said)


@pytest.mark.skipif(not pack_run.ready(ID), reason="the pack, Codex or bubblewrap is missing")
def test_jailed_plugin_eval_scores_a_skill(tmp_path, monkeypatch):
    skill = _entry().source_dir / "plugins/cicd-automation/skills/secrets-management"
    said, _ws, outcome, _ = pack_run.commands(
        tmp_path, monkeypatch, ID, "build",
        [(f"cd {_entry().source_dir}/plugins/plugin-eval && uv run plugin-eval score {skill} "
          "--depth quick --output json")])
    assert '"composite"' in said[0] and '"anti_patterns"' in said[0], (outcome, said)
