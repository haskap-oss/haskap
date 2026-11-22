# tests/entries/test_new_skill_packs.py
# Purpose: Checks the skill packs added on 2026-11-19 (Anthropic Skills, Humanizer, PM Skills,
#   Knowledge Work Data, Cloud and DevOps Skills, Education Skills, Trail of Bits Skills):
#   each one's pin, licence and area, its shelf, the skills it offers and those it leaves out (not imported, or kept and not offered, as its manifest says), that it works
#   on every kind of connection, that a pack with its own Python has a hash-locked environment
#   with what its skills need, and a run of the real, pinned Codex jailed by the broker as any
#   pack run is, against the Responses stand-in: it reads a pack's skill, writes in the working
#   copy, and cannot change the skill.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import areas, broker, manifest, packs, registry, support
from tests.entries.test_skill_packs import _codex_ready

# id: (repo, commit, licence, shelf, group, risk tier, how many skills it offers)
PACKS = {
    "anthropic-skills": ("https://github.com/anthropics/skills",
                         "e4bb5d960d87126ff3b3a8af1a104b7db67560ba", "Apache-2.0",
                         "content", "design-copy", "R2", 18),
    "humanizer": ("https://github.com/blader/humanizer",
                  "a32f24407364c74c812b43c15926d638bee1e072", "MIT",
                  "content", "design-copy", "R0", 1),
    "pm-skills": ("https://github.com/phuryn/pm-skills",
                  "9af7bfd0bc47fdad43c2eaa7a43cd13918e7aaef", "MIT",
                  "research", "plans", "R0", 69),
    "knowledge-work-data": ("https://github.com/anthropics/knowledge-work-plugins",
                            "0e0fcacddcc892eb92a1b7873ff9d68159c47571", "Apache-2.0",
                            "docs", "data", "R1", 10),
    "devops-skills": ("https://github.com/wshobson/agents",
                      "42203085cfc5736204bf0f6d436dff7e1da0bf3f", "MIT",
                      "software", "skills", "R1", 185),
    "trail-of-bits-skills": ("https://github.com/trailofbits/skills",
                             "149d7b21f4067765b82e67029730b42d228ef4b4", "CC-BY-SA-4.0",
                             "secure", "code", "R3", 97),
}
# Skills each pack leaves out, by the reasons its manifest gives: never imported (absent from
# its pinned copy), or imported and kept but not offered.
NOT_IMPORTED = {
    # Its folder carries no licence file.
    "anthropic-skills": {"doc-coauthoring"},
}
KEPT_NOT_OFFERED = {
    # Fixtures of code-improver's own tests, not skills of the pack.
    "trail-of-bits-skills": {"review-pr", "panel-review"},
    # Notices that the skills moved to phuryn/product-engineering, not skills that do the work.
    "pm-skills": {"code-review", "intended-vs-implemented", "shipping-artifacts"},
}
# A pack with its own Python: what its lockfile must pin (by hash).
PYTHON = {
    "anthropic-skills": {"pillow", "reportlab", "numpy", "openpyxl", "pandas", "markitdown",
                         "python-pptx", "pypdf", "pdfplumber", "pytesseract", "playwright",
                         "anthropic", "mcp"},
    "knowledge-work-data": {"pandas", "numpy", "scipy", "statsmodels", "matplotlib", "seaborn",
                            "plotly", "duckdb", "openpyxl", "pyarrow"},
}


def _skill_dirs(e) -> dict[str, Path]:
    return {p.parent.name if p.parent != e.source_dir else "humanizer": p.parent
            for p in e.source_dir.rglob("SKILL.md")}


@pytest.mark.parametrize("pack_id", sorted(PACKS))
def test_its_pin_licence_shelf_and_skills(pack_id):
    repo, commit, licence, shelf, group, tier, count = PACKS[pack_id]
    e = registry.entries()[pack_id]
    m = e.manifest
    assert pack_id in registry.listed()
    assert e.source_refusal() == "" and packs.problems(e) == []
    assert (m.upstream.repo, m.upstream.commit, m.upstream.licence) == (repo, commit, licence)
    assert m.kind == "skill-pack" and (m.shelf, m.group) == (shelf, group)
    assert m.risk.tier == tier and m.pack.tier <= tier and m.network.search == "none"
    assert m.network.models == "proxy-only" and not m.pack.mcp
    assert m.pack.hosts[0] == "claude-code" and "codex" in m.pack.hosts
    # Free licences, so each is in main (CC BY-SA 4.0 is free and copyleft, as Debian has it).
    assert areas.is_free(licence) and areas.area(m) == areas.MAIN
    for f in m.upstream.licence_files:
        assert (e.source_dir / f).is_file(), f
    offered = {s.name for s in m.pack.skills}
    assert len(offered) == count
    found = _skill_dirs(e)
    # Every offered skill is a SKILL.md of the pinned copy, named as its folder is.
    for s in m.pack.skills:
        assert (e.source_dir / s.path / "SKILL.md").is_file(), s.name
    # Imported means offered, but for those kept and named in its manifest.
    assert set(found) - offered == KEPT_NOT_OFFERED.get(pack_id, set())
    assert not set(found) & NOT_IMPORTED.get(pack_id, set())
    text = (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    for name in NOT_IMPORTED.get(pack_id, set()) | KEPT_NOT_OFFERED.get(pack_id, set()):
        assert name in text, f"{pack_id}'s manifest does not say why {name} is left out"


# The packs that declare an exception, and the compute it covers: Trail of Bits' Docker and kind
# steps need Haskap's container daemon, which only this computer has (bca3f9c7), so it declares
# the machine exception for every connection. Every other pack declares none.
MACHINE_ONLY = {"trail-of-bits-skills"}


# On this computer every pack works on every connection; an exception is only the declared one.
@pytest.mark.parametrize("pack_id", sorted(PACKS))
def test_it_works_on_every_connection(pack_id):
    m = registry.load_one(pack_id).manifest
    refused = {c: support.adapter_refusal(m, c, "local") for c in manifest.CONNECTIONS}
    assert len(refused) == 8 and {c: w for c, w in refused.items() if w} == {}
    if pack_id in MACHINE_ONLY:
        assert {(x.connection, tuple(x.compute)) for x in m.exceptions} == \
            {(c, ("machine",)) for c in manifest.CONNECTIONS}
    else:
        assert not m.exceptions


@pytest.mark.parametrize("pack_id", sorted(PYTHON))
def test_its_python_is_hash_locked_with_what_its_skills_need(pack_id):
    e = registry.entries()[pack_id]
    m = e.manifest
    assert (m.install.method, m.install.python, m.pack.python) == ("pip-venv", "3.12", "venv")
    assert m.pack.brief and (e.adapter_dir / m.pack.brief).is_file()
    text = (e.adapter_dir / m.install.lockfile).read_text().replace("\\\n", " ")
    reqs = [r for r in text.splitlines() if r.strip() and not r.lstrip().startswith("#")]
    assert reqs and all("==" in r and "--hash=sha256:" in r for r in reqs)
    pinned = {r.split("==")[0].strip().lower() for r in reqs}
    assert PYTHON[pack_id] <= pinned
    # Nothing that reaches a hosted service or starts a browser, but for Anthropic Skills,
    # whose webapp-testing drives its pinned headless browser and whose mcp-builder's
    # evaluation asks Anthropic's API through the run's own proxy.
    if pack_id != "anthropic-skills":
        assert not pinned & {"requests", "httpx", "kaleido", "openai", "anthropic"}


# The data plugin's connectors (remote MCP servers, each on the person's own account) are in
# its pinned copy but never given: the pack names no MCP server and is no Claude Code plugin,
# so its host is never pointed at the plugin's .mcp.json.
def test_the_data_pack_gives_no_connector():
    e = registry.entries()["knowledge-work-data"]
    assert [p.relative_to(e.source_dir).as_posix()
            for p in e.source_dir.rglob(".mcp.json")] == ["data/.mcp.json"]
    assert not e.manifest.pack.mcp and e.manifest.pack.plugin is None
    assert packs.mcp_servers(e) == {} and packs.plugin_parts(e) == ()
    assert e.manifest.network.hosts == () and e.manifest.network.web == "none"


@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed, or no sandbox")
def test_codex_jailed_follows_the_humanizer_skill(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    skills = '"$CODEX_HOME/skills"'
    steps = [call("exec_command", {"cmd": f"head -3 {skills}/humanizer/SKILL.md"}),
             call("exec_command", {"cmd": "printf 'We shipped it on Friday.\\n' > draft.md "
                                          "&& echo wrote"}),
             call("exec_command", {"cmd": f"touch {skills}/humanizer/x; echo rc=$?"}),
             text("Done.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Make this sound less like AI: 'We delved into a rich tapestry of work.'\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxh-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "humanizer", "rewrite", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert "humanizer" in json.dumps(stand.responses()[0]["body"])
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert any("name: humanizer" in o for o in outputs)
    assert any("Read-only file system" in o or "rc=1" in o for o in outputs)
    assert (tmp_path / "ws" / "draft.md").is_file()
    assert registry.entries()["humanizer"].source_refusal() == ""
