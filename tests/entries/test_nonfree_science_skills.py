# tests/entries/test_nonfree_science_skills.py
# Purpose: Checks the scientific skills whose own licences are not free, each its own entry in
#   the non-free area (as CodeQL is): What-If Oracle (CC BY-NC-SA 4.0). Its pin and partial
#   source, unchanged; its area, licence line and the question Haskap asks before a plan uses
#   it; that Scientific Skills (main) does not carry it; and its brief.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.entries import areas, packs, registry, upstream

ID = "what-if-oracle"


def _entry() -> registry.Entry:
    e = registry.get(ID)
    assert e is not None
    return e


def test_it_is_pinned_in_the_non_free_area_unchanged_with_its_licences():
    e = _entry()
    m = e.manifest
    assert str(e.source_dir).endswith(f"{upstream.NONFREE}/{ID}")
    assert e.source_refusal() == "" and packs.problems(e) == []
    rec = upstream.read_record(e.source_dir)
    assert rec["commit"] == m.upstream.commit == registry.get(
        "scientific-skills").manifest.upstream.commit
    assert set(rec["paths"]) == {"LICENSE.md", "skills/what-if-oracle"}
    front = (e.source_dir / "skills/what-if-oracle/SKILL.md").read_text()[:2000]
    assert "license: CC BY-NC-SA 4.0" in front
    for f in m.upstream.licence_files:
        assert (e.source_dir / f).is_file(), f


def test_it_is_non_free_and_asks_whether_the_work_is_non_commercial():
    m = _entry().manifest
    assert areas.area(m) == areas.NON_FREE and areas.needs(m) == ()
    assert areas.licence_line(m) == "CC BY-NC-SA 4.0 · non-free"
    assert areas.terms(m.upstream.licence)[1] == "non-commercial"
    assert areas.question(m) == (f"{ID} is free for non-commercial use only. Is this work "
                                 "non-commercial?")
    assert m.shelf == "research" and m.group == "plans"
    main = registry.get("scientific-skills").manifest
    assert ID not in {s.name for s in main.pack.skills}


def test_its_brief_names_its_skill_and_the_ask_tool(tmp_path):
    text = packs.brief(_entry(), tmp_path / "out")
    assert f"{_entry().source_dir}/skills/what-if-oracle/" in text
    assert "mcp__haskap-ask__ask_person" in text and "<!--" not in text
