# tests/entries/test_choose_facts.py
# Purpose: Checks what Haskap chooses each catalog entry by (a manifest's choose: harness.entries
#   .manifest.Choose, harness.entries.overlaps): every listed entry that serves a need another one serves
#   too has its facts, or is named here as one nothing in the catalog is like; the entries it names as
#   the better choice exist; its sources are files of its pinned source; and a manifest's bad facts are
#   refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from collections import Counter

import pytest
from pydantic import ValidationError

from harness.entries import overlaps, registry
from harness.entries.manifest import Choose
from tests.support.sources import needs_source

# The listed entries nothing else in the catalog is like, so they need no facts to be chosen by. An
# entry added to the catalog is either here or has its facts.
ALONE = {"android-skills", "devops-skills", "kokoro-onnx", "lychee", "mutmut", "paper2all",
         "pdf-math-translate", "promptfoo", "pynguin", "rea", "ruff", "rust-anything", "shellcheck",
         "steamcmd", "strudel", "syft", "vhs", "videolingo"}

LISTED = {i: e.manifest for i, e in registry.entries().items()}


def test_every_entry_near_another_has_its_facts():
    without = {i for i, m in LISTED.items() if m.choose is None}
    assert without == ALONE, "give it choose: in its manifest, or name it here"


def test_every_need_is_served_by_more_than_one_entry():
    served = Counter(n for m in LISTED.values() if m.choose for n in m.choose.needs)
    assert set(served) == set(overlaps.NEEDS) and min(served.values()) >= 2


# The better choice it names is in the catalog, and at least one serves a need it serves too.
@pytest.mark.parametrize("entry", sorted(set(LISTED) - ALONE))
def test_the_alternatives_exist_and_are_near(entry):
    m = LISTED[entry]
    named = {x.entry for x in m.choose.instead}
    assert named <= set(LISTED) - {entry}
    assert named & set(overlaps.near(m, LISTED))


# Each source is a file of the pinned source (where it is fetched) or the manifest itself.
@pytest.mark.parametrize("entry", sorted(set(LISTED) - ALONE))
def test_the_sources_exist(entry):
    m = LISTED[entry]
    files = [s for s in m.choose.sources if s != "manifest.yaml"]
    if not files:
        return
    needs_source(entry)
    folder = registry.get(entry).source_dir
    assert all((folder / f).is_file() for f in files)


GOOD = {"for": ["slides"], "best_at": "Something it does better than the others do.",
        "instead": [{"entry": "marp", "when": "a plain deck is enough"}], "sources": ["README.md"]}


def test_the_facts_are_read():
    c = Choose.model_validate(GOOD)
    assert c.needs == ("slides",) and c.instead[0].entry == "marp" and c.takes == ()


@pytest.mark.parametrize("change", [
    {"for": ["no-such-need"]}, {"for": []}, {"best_at": "Good."}, {"instead": []}, {"sources": []},
    {"instead": GOOD["instead"] * 2}, {"sources": ["../README.md"]}, {"takes": ["x"]}, {"fast": True}])
def test_bad_facts_are_refused(change):
    with pytest.raises(ValidationError):
        Choose.model_validate({**GOOD, **change})


def test_an_entry_is_never_its_own_alternative():
    m = LISTED["marp"]
    doc = m.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    doc["choose"]["instead"][0]["entry"] = "marp"
    with pytest.raises(ValidationError, match="names other entries"):
        type(m).model_validate(doc)
