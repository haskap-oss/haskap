# tests/entries/test_impeccable_pack.py
# Purpose: Checks the Impeccable entry ("Design or polish my app's interface"): a skill pack of
#   its one design skill, unchanged at its skill-v4.10.0 release (Apache-2.0, with its NOTICE),
#   on every kind of connection through its hosts; that its pinned copy carries no engine
#   binary (its launcher would download one) and its skill has the "Launcher unavailable" path
#   the brief sends its host down; that the brief forbids the launcher and any download, names
#   every launcher verb the skill's note says does not run, and suggests no account; and,
#   where Codex is installed, the real jail against a stand-in model: Codex is given the brief,
#   reads the skill, writes in the working copy and cannot change the skill.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py impeccable
#   claude-code/<model> design.

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import areas, broker, manifest, packs, registry, support
from tests.entries.test_skill_packs import _codex_ready

SKILL = ".agents/skills/impeccable"
# The launcher's verbs that need its engine, as the brief names them (each one a
# `scripts/impeccable <verb>` of the skill's own references).
ENGINE_VERBS = ("live", "generate", "hooks", "doctor", "foundations", "pin", "detect", "shot",
                "motion-capture", "signals", "critique-storage", "audit-storage",
                "concept-seed", "serve-question", "generate-image", "comp-spec", "build-phase",
                "comp-diff")


def _entry() -> registry.Entry:
    e = registry.get("impeccable")
    assert e is not None, "impeccable is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_one_skill():
    e = _entry()
    m = e.manifest
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        "https://github.com/pbakaus/impeccable", "b49177d32788f2dc585c42831d845dacf1ebed2c",
        "skill-v4.10.0", "Apache-2.0")
    assert e.source_refusal() == "" and packs.problems(e) == []
    assert areas.is_free(m.upstream.licence) and areas.area(m) == areas.MAIN
    for f in m.upstream.licence_files:
        assert (e.source_dir / f).is_file(), f
    assert m.kind == "skill-pack" and (m.shelf, m.group) == ("software", "skills")
    assert [(s.name, s.path, s.risk) for s in m.pack.skills] == [("impeccable", SKILL, "R1")]
    assert m.risk.tier == "R1" and m.install.method == "none" and m.compute.machine is True
    assert m.network.models == "proxy-only" and m.network.search == "none"
    assert not (m.pack.mcp or m.pack.tools or m.pack.python or m.pack.plugin)
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    # Its controls are its hosts', each named with how it is delivered.
    for h in packs.hosts(m):
        assert h.manifest.controls == m.controls
    # Its credit names it, its licence and its pinned version.
    assert m.controls["credit"] == "graph-node"
    # Its only skill folder is the only SKILL.md of the pinned copy.
    assert [p.parent for p in e.source_dir.rglob("SKILL.md")] == [e.source_dir / SKILL]


def test_it_works_on_every_connection():
    m = registry.load_one("impeccable").manifest
    refused = {c: support.adapter_refusal(m, c, "local") for c in manifest.CONNECTIONS}
    assert len(refused) == 8 and {c: w for c, w in refused.items() if w} == {}
    assert not m.exceptions


def test_its_pinned_copy_has_no_engine_binary_and_its_skill_a_way_without_it():
    root = _entry().source_dir / SKILL
    scripts = root / "scripts"
    # The engine would be at scripts/bin/<os>-<arch>/; it is not in the repository.
    assert not (scripts / "bin").exists()
    for f in _entry().source_dir.rglob("*"):
        if f.is_file():
            head = f.read_bytes()[:4]
            assert head != b"\x7fELF" and head[:2] != b"MZ" and head not in (
                b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"), f"{f} is a program binary"
    # Its launcher fetches that engine; its skill says what to do when it cannot run.
    assert "releases/download" in (scripts / "impeccable").read_text()
    text = (root / "SKILL.md").read_text(encoding="utf-8")
    assert "**Launcher unavailable:**" in text and "read existing PRODUCT.md and DESIGN.md" in text
    # Each of its own sub-agents has its inline role file, which the brief points to.
    roles = {p.stem.removeprefix("impeccable_").replace("_", "-")
             for p in (root / "agents").glob("*.toml")}
    assert roles and roles == {p.stem for p in (root / "reference" / "degraded").glob("*.md")}


def test_its_brief_forbids_the_engine_and_names_what_does_not_run():
    e = _entry()
    text = " ".join(packs.brief(e, Path("/out")).split())
    assert str(e.source_dir / SKILL) in text
    assert "Do not run `scripts/impeccable`" in text and "Launcher" in text
    assert "do not download or install that engine" in text
    assert "reference/degraded/" in text and "Nobody is there to answer questions" in text
    assert "npx impeccable login" in text and "Do not suggest signing in" in text
    # Every verb the brief names is one the skill's references call through the launcher.
    called = set()
    for f in (e.source_dir / SKILL).rglob("*.md"):
        called |= set(re.findall(r"scripts/impeccable ([a-z-]+)", f.read_text(encoding="utf-8")))
    called |= {"live", "generate", "hooks", "doctor", "foundations"}  # its own commands
    for verb in ENGINE_VERBS:
        assert f"`{verb}`" in text, verb
        assert verb in called, verb
    # The manifest's note on the skill says the same in plain words.
    note = e.manifest.pack.skills[0].note
    for words in ("live", "generate", "hooks", "doctor", "foundations", "pin", "detector",
                  "screenshots", "comp-led"):
        assert words in note, words


@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed, or no sandbox")
def test_codex_jailed_reads_the_skill_and_edits_only_the_working_copy(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    skills = '"$CODEX_HOME/skills"'
    steps = [call("exec_command", {"cmd": f"head -3 {skills}/impeccable/SKILL.md; "
                                          f"head -3 {skills}/impeccable/reference/craft-floor.md"}),
             call("exec_command", {"cmd": "printf '<button class=\"pay\">Pay</button>\\n' "
                                          "> index.html && echo wrote"}),
             call("exec_command", {"cmd": f"touch {skills}/impeccable/x; echo rc=$?"}),
             text("Done: the button polished.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "index.html").write_text("<button>Pay</button>\n")
    task = tmp_path / "task.md"
    task.write_text("Polish the checkout button.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxi-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "impeccable", "design", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    first = json.dumps(stand.responses()[0]["body"])
    assert "impeccable" in first and "Launcher unavailable" in first
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert any("name: impeccable" in o for o in outputs)
    assert any("Read-only file system" in o or "rc=1" in o for o in outputs)
    assert 'class="pay"' in (ws / "index.html").read_text()
    assert _entry().source_refusal() == ""
