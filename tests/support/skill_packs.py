# tests/support/skill_packs.py
# Purpose: Skill packs installed on this computer, for the tests of what a pack's skills do in
#   Haskap: chosen packs each get a source of their own under the test's folder holding the
#   SKILL.md of the skills given (its other files are not needed), read as the pinned commit; every
#   other skill pack (and own client with an agent mode) reads as not installed. Nothing else of the catalog changes.
# Used by: tests/planning/test_custom_agent_skills.py, tests/haskap_agents/test_opening.py,
#   tests/ui/test_skill_packs_ui.py.
#
# The checkout's catalog_upstream sources are fetched only when a pack is installed (and are
# git-ignored), so a test cannot rely on them: this stands in for an installation, through the
# same functions the catalog and Haskap read (harness.entries.registry, .install, .upstream).

from __future__ import annotations

import dataclasses
from pathlib import Path

from harness.entries import install, registry, upstream
from harness.haskap_agents import catalog_view


# Makes the packs of ``installed`` ({entry id: {skill name: its SKILL.md text}}) installed, with
#   those skills' SKILL.md in a source of their own under ``tmp_path``, and every other skill pack
#   not installed, for the rest of the test.
# Returns: {entry id: its source folder}.
def install_packs(monkeypatch, tmp_path: Path, installed: dict[str, dict[str, str]]) -> dict:
    real_get, real_entries = registry.get, registry.entries
    real_refusal, real_installed = upstream.refusal, install.installed
    made: dict[str, registry.Entry] = {}
    for eid, skills in installed.items():
        e = real_get(eid)
        assert e is not None and e.manifest.pack is not None, eid
        root = Path(tmp_path) / "installed-packs" / eid
        root.mkdir(parents=True, exist_ok=True)
        (root / "README.md").write_text(f"{e.manifest.name}\n", encoding="utf-8")
        for s in e.manifest.pack.skills:
            if s.name in skills:
                f = root / s.path / "SKILL.md"
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(skills[s.name], encoding="utf-8")
        made[eid] = dataclasses.replace(e, source_dir=root)
    roots = {m.source_dir for m in made.values()}

    def get(entry_id, base=None):
        if base is None and entry_id in made:
            return made[entry_id]
        return real_get(entry_id, base)

    def entries(base=None):
        got = real_entries(base)
        return {i: made.get(i, x) for i, x in got.items()} if base is None else got

    def refusal(root, commit):
        return "" if Path(root) in roots else real_refusal(root, commit)

    # (An own client's agent mode offers its pack's skills as a skill pack does: browser-use's.)
    def installed_(entry):
        if entry.manifest.pack is not None:
            return entry.source_dir if entry.id in made else None
        return real_installed(entry)

    monkeypatch.setattr(registry, "get", get)
    monkeypatch.setattr(registry, "entries", entries)
    monkeypatch.setattr(upstream, "refusal", refusal)
    monkeypatch.setattr(install, "installed", installed_)
    monkeypatch.setattr(catalog_view, "_CHECKED", set())
    return {i: m.source_dir for i, m in made.items()}
