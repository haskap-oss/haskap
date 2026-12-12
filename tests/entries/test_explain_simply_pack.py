# tests/entries/test_explain_simply_pack.py
# Purpose: Checks the Explain Simply pack (pm-claude-skills' explain-simply, in part): its pin,
#   the one skill it offers, its shelf, that it works on every kind of connection, that it is
#   the skill the group chat's Explainer and a run's "Explain this" run, and a run of the real,
#   pinned Codex jailed by the broker as any pack run is, against the Responses stand-in: it
#   reads the skill, writes its explanation in the working copy, and cannot change the skill.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, manifest, packs, registry, support
from tests.entries.test_skill_packs import _codex_ready

PIN = "e0009a385c480fb0b5687e7412df67c7c64f7cee"


def test_its_pin_its_skill_and_its_shelf():
    e = registry.entries()["explain-simply"]
    m = e.manifest
    assert "explain-simply" in registry.listed()
    assert e.source_refusal() == "" and packs.problems(e) == []
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        "https://github.com/mohitagw15856/pm-claude-skills", PIN, "v84.0.0", "MIT")
    # The same release as Plan Critique, imported in part: the skill and the licence only.
    assert registry.entries()["plan-critique"].manifest.upstream.commit == PIN
    assert sorted(p.name for p in e.source_dir.iterdir() if not p.name.startswith(".")) == [
        "LICENSE", "skills"]
    assert [s.name for s in m.pack.skills] == ["explain-simply"]
    assert m.kind == "skill-pack" and m.risk.tier == "R0" and m.network.search == "none"
    assert (m.shelf, m.group) == ("docs", "documents")
    assert m.pack.hosts[0] == "claude-code" and "codex" in m.pack.hosts
    skill = (e.source_dir / "skills" / "explain-simply" / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\nname: explain-simply\n")


def test_it_works_on_every_connection():
    m = registry.load_one("explain-simply").manifest
    refused = {c: support.adapter_refusal(m, c, "local") for c in manifest.CONNECTIONS}
    assert len(refused) == 8 and {c: w for c, w in refused.items() if w} == {}
    assert not m.exceptions


def test_it_is_the_explainers_skill_and_explain_this_s():
    from harness.haskap_agents import groupchat
    from harness.host import needs_you

    g = groupchat.find("@Explainer")
    assert g is not None and (g.entry, g.skill) == ("explain-simply", "explain-simply")
    assert groupchat.skill_text(g).startswith("---\nname: explain-simply\n")
    assert groupchat.source_of(g)["licence"] == "MIT"
    assert groupchat.skill_text(g) in needs_you.instructions()


@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed, or no sandbox")
def test_codex_jailed_follows_the_skill(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    skills = '"$CODEX_HOME/skills"'
    steps = [call("exec_command", {"cmd": f"head -3 {skills}/explain-simply/SKILL.md"}),
             call("exec_command", {"cmd": "printf '# In plain English\\n\\nA gist.\\n' > "
                                          "explained.md && echo wrote"}),
             call("exec_command", {"cmd": f"touch {skills}/explain-simply/x; echo rc=$?"}),
             text("Done.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Explain what an API rate limit is, for a total beginner.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "explain-simply", "explain", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert "explain-simply" in json.dumps(stand.responses()[0]["body"])
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert any("name: explain-simply" in o for o in outputs)
    assert any("Read-only file system" in o or "rc=1" in o for o in outputs)
    assert (tmp_path / "ws" / "explained.md").is_file()
    assert registry.entries()["explain-simply"].source_refusal() == ""
