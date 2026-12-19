# tests/entries/test_pm_claude_skills.py
# Purpose: Checks PM Claude Skills, the one entry of mohitagw15856/pm-claude-skills: its pin, every
#   skill of its library offered (red-team-review, assumption-audit and explain-simply, once Plan
#   Critique and Explain Simply, among them), its MCP server pinned, its plan critique Critics
#   Haskap's group chat can invite, its explain-simply the skill a run's "Explain this" runs (no
#   guest of the group chat: Haskap gives no pack a role of its own making), that it works on every
#   kind of connection, and a run of the real, pinned Codex jailed by the broker as any pack run
#   is, against the Responses stand-in: it reads the pack's skill, writes its answer in the working
#   copy, and cannot change the skills.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, manifest, packs, registry, support, upstream
from tests.entries.test_skill_packs import _codex_ready
from tests.support.sources import assert_source

ID = "pm-claude-skills"
REPO = "https://github.com/mohitagw15856/pm-claude-skills"
PIN = "e0009a385c480fb0b5687e7412df67c7c64f7cee"


def test_one_entry_with_every_skill_of_its_library():
    e = registry.entries()[ID]
    m = e.manifest
    listed = set(registry.listed())
    assert ID in listed and not {"plan-critique", "explain-simply"} & listed
    assert [i for i in listed if registry.load_one(i).manifest.upstream.repo == REPO] == [ID]
    assert_source(e)
    assert packs.problems(e) == []
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        REPO, PIN, "v84.0.0", "MIT")
    # Every SKILL.md of skills/, under its folder's name, its own name too.
    found = sorted(p.parent.name for p in (e.source_dir / "skills").glob("*/SKILL.md"))
    assert [s.name for s in m.pack.skills] == found and len(found) == 1386
    assert all(s.path == f"skills/{s.name}" for s in m.pack.skills)
    assert {"red-team-review", "assumption-audit", "explain-simply"} <= set(found)
    # A skill that bundles a script runs it (R1); the rest are instructions (R0).
    for s in m.pack.skills:
        code = any(p.suffix in (".py", ".sh", ".js", ".mjs", ".ts", ".rb")
                   for p in (e.source_dir / s.path).rglob("*") if p.is_file())
        assert s.risk == ("R1" if code else "R0"), s.name
    assert m.kind == "skill-pack" and m.risk.tier == "R1" and m.network.search == "none"
    assert m.pack.hosts[0] == "claude-code" and "codex" in m.pack.hosts
    assert {p.id for p in m.entry_points} == {"work", "critique", "explain"}
    skill = (e.source_dir / "skills" / "explain-simply" / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\nname: explain-simply\n")
    # What its MCP server reads, kept; nothing else of the repository.
    assert sorted(upstream.read_record(e.source_dir)["paths"]) == sorted([
        "LICENSE", "skills", "mcp", "bin/lib/inputs.mjs", "package.json", "skill-tiers.json",
        "schemas/skills", "workflows.json", "skill-dupes-allow.json"])


def test_its_mcp_server_is_pinned_and_reads_only_its_library():
    e = registry.entries()[ID]
    m = e.manifest
    server = m.pack.mcp["pm-skills"]
    assert server.command == "node/bin/node" == m.install.program
    assert server.args == ("{source}/mcp/server.mjs",)
    assert set(server.tools) == {"check_contrast", "run_skill", "list_skills", "search_skills",
                                 "disambiguate_skill", "get_skill", "get_skill_contract",
                                 "get_skill_inputs", "list_workflows", "get_workflow"}
    text = (e.source_dir / "mcp" / "server.mjs").read_text(encoding="utf-8")
    # Every tool it lists is one it has, and it reaches no network and writes nothing.
    assert all(f"name: '{t}'" in text for t in server.tools)
    assert "fetch(" not in text and "writeFile" not in text
    assert not m.network.hosts and m.network.web == "none"


def test_it_works_on_every_connection():
    m = registry.load_one(ID).manifest
    refused = {c: support.adapter_refusal(m, c, "local") for c in manifest.CONNECTIONS}
    assert len(refused) == 8 and {c: w for c, w in refused.items() if w} == {}
    assert not m.exceptions


def test_the_plan_critique_skills_are_critics_the_group_chat_can_invite():
    from harness.haskap_agents import groupchat

    for gid, skill in (("red-team", "red-team-review"), ("assumptions", "assumption-audit")):
        g = groupchat.find(gid)
        assert g is not None and (g.entry, g.skill) == (ID, skill)
        assert groupchat.skill_text(g).lstrip().startswith("---")
        assert groupchat.source_of(g)["repo"] == REPO
    assert groupchat.find("Red team") is groupchat.find("@red-team")


def test_its_explain_simply_is_explain_this_s_skill_and_no_guest():
    from harness.haskap_agents import groupchat
    from harness.host import needs_you

    assert groupchat.find("@Explainer") is None
    g = needs_you.skill_guest()
    assert (g.entry, g.skill) == (ID, "explain-simply")
    assert groupchat.skill_text(g).startswith("---\nname: explain-simply\n")
    assert groupchat.source_of(g)["licence"] == "MIT"
    assert groupchat.skill_text(g) in needs_you.instructions()


# Its MCP server runs from its installation (pinned Node), so a run needs it installed.
def _installed() -> bool:
    from harness.entries import install

    e = registry.get(ID)
    return e is not None and install.installed(e) is not None


@pytest.mark.skipif(not _codex_ready() or not _installed(),
                    reason="Codex or PM Claude Skills is not installed, or no sandbox")
@pytest.mark.parametrize("point, skill, wrote", [
    ("critique", "red-team-review", "review.md"), ("explain", "explain-simply", "explained.md")])
def test_codex_jailed_follows_a_pack_skill(tmp_path, point, skill, wrote):
    pack_id = ID
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    skills = '"$CODEX_HOME/skills"'
    # (Each given two minutes to finish: a jailed command on a busy Windows PC may take more
    # than Codex's default ten seconds to start.)
    wait = {"yield_time_ms": 120000}
    steps = [call("exec_command", {"cmd": f"head -3 {skills}/{skill}/SKILL.md", **wait}),
             call("exec_command", {"cmd": f"printf '# Done\\n\\nOne line.\\n' > {wrote} "
                                          "&& echo wrote", **wait}),
             call("exec_command", {"cmd": f"touch {skills}/{skill}/x; echo rc=$?", **wait}),
             text("Done.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Review this: we launch on Friday with no tests.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hx3-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            pack_id, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert all(s in json.dumps(stand.responses()[0]["body"]) for s in (skill, "pm-skills"))
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert any(f"name: {skill}" in o for o in outputs), outputs
    assert any("Read-only file system" in o or "rc=1" in o for o in outputs)
    assert (tmp_path / "ws" / wrote).is_file()
    assert_source(registry.entries()[pack_id])
