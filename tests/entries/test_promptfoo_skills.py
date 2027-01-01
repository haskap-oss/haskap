# tests/entries/test_promptfoo_skills.py
# Purpose: promptfoo's agent mode with the four skills promptfoo publishes: every one of them is
#   given, their `npx promptfoo` is the pinned promptfoo with its server's settings, and the
#   history of evals an agent makes is the entry's own, kept for the next run and its viewer.
# Used by: pytest. The jailed test is skipped where promptfoo, Codex or the sandbox is missing.

from __future__ import annotations

import json
import re

import pytest

from harness.entries import homes, manifest, pack_kept, packs, registry
from tests.support import pack_run

ID = "promptfoo"
CONFIG = """description: Greeting
prompts: ['Hello {{name}}']
providers: [echo]
tests:
  - {vars: {name: Ada}, assert: [{type: contains, value: Ada}]}
  - {vars: {name: Bo}, assert: [{type: contains, value: Ada}]}
"""


def test_it_gives_every_skill_promptfoo_publishes():
    e = registry.get(ID)
    pack = e.manifest.pack
    published = {p.parent.name for p in
                 (e.source_dir / "plugins/promptfoo/skills").glob("*/SKILL.md")}
    assert {s.name for s in pack.skills} == published and len(published) == 4
    assert packs.problems(e) == []
    assert {"promptfoo", "npx"} == set(pack.adapter_tools)


def test_its_command_has_the_servers_settings():
    e = registry.get(ID)
    server = e.manifest.pack.mcp["promptfoo"]
    text = (e.adapter_dir / "shim/promptfoo.mjs").read_text("utf-8")
    assert set(re.findall(r"^  +([A-Z_]+): ", text, re.MULTILINE)) == set(server.env)
    # What the person's promptfoo Cloud account turns on again is the same.
    cloud = text[text.index("const cloud"):text.index("const env")]
    assert set(re.findall(r"^  ([A-Z_]+): ", cloud, re.MULTILINE)) == set(
        server.by_account["promptfoo-cloud"].unset)


def test_its_history_is_the_folder_its_own_runs_use(monkeypatch, tmp_path):
    e = registry.get(ID)
    assert "promptfoo" in e.manifest.pack.keeps and e.manifest.sandbox.home
    runner = (e.adapter_dir / "runner.py").read_text("utf-8")
    assert 'PROMPTFOO_CONFIG_DIR=str(home / "promptfoo")' in runner
    assert '"HASKAP_TRANSFORMERS_CACHE": str(home / "transformers")' in runner
    assert pack_kept.apart(e) == tuple(e.manifest.pack.keeps)


def test_a_kept_folder_is_never_a_homes_own_settings():
    pack = registry.get(ID).manifest.pack.model_dump()
    for bad in (".config", ".ssh/x", "../x", ".gnupg", "/etc/x"):
        with pytest.raises(ValueError):
            manifest.Pack(**{**pack, "keeps": [bad]})


@pytest.mark.skipif(not pack_run.ready(ID), reason="promptfoo, Codex or bubblewrap is missing")
def test_jailed_a_skills_commands_run_and_the_next_run_has_its_history(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "homes" / i)
    files = {"promptfooconfig.yaml": CONFIG}
    said, ws, outcome, _ = pack_run.commands(
        tmp_path / "one", monkeypatch, ID, "test",
        ["npx promptfoo --version", "npx -y promptfoo@latest validate config -c promptfooconfig.yaml",
         "npx promptfoo eval -c promptfooconfig.yaml -o out.json --no-cache --no-share",
         "npx promptfoo@0.1.0 --version",
         "node --version"],
        files=files)
    assert "0.125.1" in said[0], (outcome, said)
    assert "valid" in said[1].lower(), said[1]
    stats = json.loads((ws / "out.json").read_text())["results"]["stats"]
    assert (stats["successes"], stats["failures"], stats["errors"]) == (1, 1, 0), said[2]
    # Another version is not here, and none is fetched or stood in for.
    assert "0.125.1" not in said[3], said[3]
    assert "v24." in said[4], said[4]
    assert list((tmp_path / "homes" / ID).glob("by-project/*/promptfoo/promptfoo.db"))
    said, *_ = pack_run.commands(tmp_path / "two", monkeypatch, ID, "test",
                                 ["promptfoo list evals"], files=files)
    assert "Greeting" in said[0] or re.search(r"eval-\w+", said[0]), said[0]
