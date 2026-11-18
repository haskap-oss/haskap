# tests/entries/test_batch3_packs.py
# Purpose: Checks the Legal and Finance packs (Anthropic's knowledge-work-plugins, in part) and
#   the Plan Critique pack (pm-claude-skills' red-team-review and assumption-audit): each one's
#   pin, the skills it offers and leaves out, that no connector of the plugins is ever given,
#   that the Plan Critique skills are Critics the Task Planner's group chat can invite, and a
#   run of the real, pinned Codex jailed by the broker as any pack run is, against the
#   Responses stand-in: it reads a pack's skill, writes its answer in the working copy, and
#   cannot change the skills.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, packs, registry
from tests.entries.test_skill_packs import _codex_ready
from tests.support.unlisted import list_for_test

KW = "e91a134584eb798bac7fb0379358006a2b63b965"
OFFERED = {
    "knowledge-work-legal": {"review-contract", "triage-nda", "legal-risk-assessment",
                             "compliance-check", "legal-response", "brief", "vendor-check"},
    "knowledge-work-finance": {"audit-support", "close-management", "financial-statements",
                               "journal-entry", "journal-entry-prep", "reconciliation",
                               "sox-testing", "variance-analysis"},
    "plan-critique": {"red-team-review", "assumption-audit"},
}


# The Legal and Finance packs are not listed (finance is not Haskap's; legal went with it):
# their adapters are tested as they were, answered for by the registry in each test.
@pytest.fixture(autouse=True)
def _listed_here(monkeypatch):
    list_for_test(monkeypatch, "knowledge-work-legal", "knowledge-work-finance")


@pytest.mark.parametrize("pack_id", sorted(OFFERED))
def test_each_pack_its_pin_and_its_skills(pack_id):
    e = registry.entries()[pack_id]
    m = e.manifest
    assert e.source_refusal() == "" and packs.problems(e) == []
    assert {s.name for s in m.pack.skills} == OFFERED[pack_id]
    assert m.risk.tier == "R0" and m.network.search == "none"
    if pack_id.startswith("knowledge-work"):
        assert (m.upstream.commit, m.upstream.licence) == (KW, "Apache-2.0")
        # The plugin's connectors (its .mcp.json) are kept in the pinned copy but never given:
        # a host is offered only the skills' folders, and the pack names no MCP server.
        assert not m.pack.mcp
        for s in m.pack.skills:
            assert not list((e.source_dir / s.path).rglob(".mcp.json"))
    else:
        assert (m.upstream.tag, m.upstream.licence) == ("v84.0.0", "MIT")


def test_the_legal_pack_leaves_out_what_sends_or_reads_mail():
    names = {s.name for s in registry.entries()["knowledge-work-legal"].manifest.pack.skills}
    assert not names & {"signature-request", "meeting-briefing"}
    # Neither sales nor customer support is imported: their skills are built on a CRM or a
    # support platform's connector.
    assert "knowledge-work-sales" not in registry.entries()
    assert "knowledge-work-support" not in registry.entries()


def test_the_plan_critique_skills_are_critics_the_group_chat_can_invite():
    from harness.haskap_agents import groupchat

    for gid, skill in (("red-team", "red-team-review"), ("assumptions", "assumption-audit")):
        g = groupchat.find(gid)
        assert g is not None and (g.entry, g.skill) == ("plan-critique", skill)
        assert groupchat.skill_text(g).lstrip().startswith("---")
        assert groupchat.source_of(g)["repo"] == "https://github.com/mohitagw15856/pm-claude-skills"
    assert groupchat.find("Red team") is groupchat.find("@red-team")


@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed, or no sandbox")
@pytest.mark.parametrize("pack_id, point, skill", [
    ("knowledge-work-legal", "review", "triage-nda"),
    ("plan-critique", "critique", "red-team-review")])
def test_codex_jailed_follows_a_pack_skill(tmp_path, pack_id, point, skill):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    skills = '"$CODEX_HOME/skills"'
    steps = [call("exec_command", {"cmd": f"head -3 {skills}/{skill}/SKILL.md"}),
             call("exec_command", {"cmd": "printf '# Review\\n\\nOne risk.\\n' > review.md "
                                          "&& echo wrote"}),
             call("exec_command", {"cmd": f"touch {skills}/{skill}/x; echo rc=$?"}),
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
    assert all(s in json.dumps(stand.responses()[0]["body"]) for s in OFFERED[pack_id])
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert any(f"name: {skill}" in o for o in outputs)
    assert any("Read-only file system" in o or "rc=1" in o for o in outputs)
    assert (tmp_path / "ws" / "review.md").is_file()
    assert registry.entries()[pack_id].source_refusal() == ""
