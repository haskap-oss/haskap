# tests/entries/test_scientific_writer.py
# Purpose: Checks the Scientific Writer skill pack (K-Dense's claude-scientific-writer, in part):
#   its pinned release, the skills it offers and leaves out, and a run of the real, pinned
#   Codex jailed by the broker as any pack run is, against the Responses stand-in on an API
#   key: its instructions list the pack's skills, it reads the writing skill and runs a
#   venue-templates script through its shell (each command checked by Haskap's hook), writes
#   its draft in the working copy, and cannot change the skills.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, packs, registry
from tests.entries.test_skill_packs import _codex_ready

OFFERED = {"scientific-writing", "research-grants", "literature-review", "venue-templates",
           "peer-review", "scientific-critical-thinking", "hypothesis-generation"}


def test_its_release_and_the_skills_it_offers():
    e = registry.entries()["scientific-writer"]
    m = e.manifest
    assert e.source_refusal() == "" and packs.problems(e) == []
    assert (m.upstream.tag, m.upstream.commit, m.upstream.licence) == (
        "v2.9.1", "a2cbb1cc004014493dfe3dcd043f8f3a18134f86", "MIT")
    assert {s.name for s in m.pack.skills} == OFFERED
    # Kept but not offered: its SKILL.md names no skill.
    assert (e.source_dir / "skills" / "scholar-evaluation").is_dir()
    # Never imported: skills that need a key, the network or LaTeX, and the medical ones.
    for gone in ("research-lookup", "generate-image", "scientific-schematics",
                 "citation-management", "latex-posters", "clinical-reports",
                 "treatment-plans", "document-skills"):
        assert not (e.source_dir / "skills" / gone).exists(), gone
    # Its host searches through Haskap (when the run allows it): it delivers the host's cap.
    assert m.network.search == "none" and m.controls["search_cap"] == "run-limit"
    assert m.risk.tier == "R1" and m.pack.hosts[0] == "claude-code"


@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed, or no sandbox")
def test_codex_jailed_writes_a_draft_from_the_packs_skills(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    skills = '"$CODEX_HOME/skills"'
    steps = [call("exec_command", {"cmd": f"head -3 {skills}/scientific-writing/SKILL.md"}),
             call("exec_command", {"cmd": f"python3 {skills}/venue-templates/scripts/"
                                          "query_template.py --help | head -2"}),
             call("exec_command", {"cmd": "printf '# Abstract\\n\\nHaskap is hardy.\\n' "
                                          "> abstract.md && echo wrote"}),
             call("exec_command", {"cmd": f"touch {skills}/peer-review/x; echo rc=$?"}),
             text("Done.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Write the abstract of a short paper on haskap hardiness.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    events: list[dict] = []
    try:
        outcome = entry_run.run_entry(
            "scientific-writer", "write", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            on_event=events.append)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    first = json.dumps(stand.responses()[0]["body"])
    assert all(s in first for s in OFFERED) and "scholar-evaluation" not in first
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert any("name: scientific-writing" in o for o in outputs)
    assert any("usage" in o.lower() for o in outputs)          # the template script ran
    assert any("Read-only file system" in o or "rc=1" in o for o in outputs)
    assert (tmp_path / "ws" / "abstract.md").read_text().startswith("# Abstract")
    e = registry.entries()["scientific-writer"]
    assert e.source_refusal() == "" and not (e.source_dir / "skills" / "peer-review" / "x"
                                             ).exists()
    started = next(x for x in events if x["event"] == "adapter_started")
    assert (started["entry_id"], started["commit"], started["host"]) == (
        "scientific-writer", e.manifest.upstream.commit, "codex")
