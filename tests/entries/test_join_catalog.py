# tests/entries/test_join_catalog.py
# Purpose: Tests of scripts/join_catalog.py, which writes everything outside a new adapter's own folder
#   that names it: its place in the list, the counts, the guide's row and its notice, once.

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def join(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("join_catalog", ROOT / "scripts/join_catalog.py")
    made = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "join_catalog", made)
    spec.loader.exec_module(made)
    return made


# Writes a small checkout: two listed entries, and a new adapter ``new-one`` beside them.
def _checkout(root: Path) -> Path:
    def entry(i, shelf):
        d = root / "adapters" / f"{i.replace('-', '_')}_adapter"
        d.mkdir(parents=True)
        (d / "manifest.yaml").write_text(yaml.safe_dump({
            "id": i, "name": i.title(), "summary": "Does one thing.", "shelf": shelf, "group": "g",
            "upstream": {"repo": f"https://github.com/acme/{i}", "commit": (i[0] * 40)[:40],
                         "tag": "v1", "licence": "MIT", "authors": "Acme"}}), encoding="utf-8")

    entry("first", "a")
    entry("second", "b")
    entry("new-one", "a")
    (root / "adapters/index.yaml").write_text("# kept\nentries:\n  # a\n  - first\n  # b\n  - second\n",
                                              encoding="utf-8")
    (root / "docs/guides").mkdir(parents=True)
    (root / "docs/i18n/de").mkdir(parents=True)
    (root / "README.md").write_text("proposes a workflow from 2 catalog entries\n", encoding="utf-8")
    (root / "docs/i18n/de/README.md").write_text("aus 2 Einträgen, seit 2026\n", encoding="utf-8")
    (root / "docs/guides/entries.md").write_text(
        "lists the 2 catalog entries, 2 at a time\n\n| Entry | Does |\n|---|---|\n| [First](x) | y |\n"
        "| [Second](x) | y |\n\nAfter.\n", encoding="utf-8")
    (root / "THIRD_PARTY_NOTICES.md").write_text("# Notices\n\n* first (acme/first)\n\n## Project memory\n",
                                                 encoding="utf-8")
    return root


def test_a_new_adapter_is_written_everywhere_once(join, tmp_path):
    root = _checkout(tmp_path)
    assert join.index_line(root, "new-one") and join.guide_row(root, "new-one") \
        and join.notice(root, "new-one")
    assert join.counts(root) == ["README.md", "docs/i18n/de/README.md", "docs/guides/entries.md"]
    index = (root / "adapters/index.yaml").read_text(encoding="utf-8")
    assert index == "# kept\nentries:\n  # a\n  - first\n  - new-one\n  # b\n  - second\n"
    assert "aus 3 Einträgen, seit 2026" in (root / "docs/i18n/de/README.md").read_text(encoding="utf-8")
    guide = (root / "docs/guides/entries.md").read_text(encoding="utf-8")
    assert "lists the 3 catalog entries, 2 at a time" in guide
    assert "| [Second](x) | y |\n| [New-One](https://github.com/acme/new-one) v1 | Does one thing | MIT " \
           "| Yes |\n\nAfter." in guide
    notes = (root / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert notes.index("* new-one v1 (acme/new-one, commit") < notes.index("## Project memory")
    before = {p: p.read_text(encoding="utf-8") for p in root.rglob("*.*") if p.is_file()}
    assert not join.index_line(root, "new-one") and not join.guide_row(root, "new-one") \
        and not join.notice(root, "new-one") and join.counts(root) == []
    assert before == {p: p.read_text(encoding="utf-8") for p in root.rglob("*.*") if p.is_file()}
