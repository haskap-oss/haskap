# tests/planning/test_workflow_sections.py
# Purpose: Checks that the Workflows page's categories come from one catalogue file,
#   harness/catalog/library.yaml, and that the API, Help and docs say the same.
# Used by: pytest (scripts/run_tests.py collects it).
# The file groups the workflow blueprints and Haskap's workflows made agent by agent (Design a CAD part)
# into the page's categories and gives each card a one-sentence summary, what it is best for and,
# where they help, its limits and how it differs from a similar workflow. It is presentation
# only: every one appears in it exactly once, in one category; an entry that names neither is
# refused; the blueprints' own files (hashed
# and pinned for saved plans) do not change, so a saved definition stays valid when the file
# changes; and a category limits nothing about which workflows a stack combines.

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
import yaml

from harness.config import load_config
from harness.workflow import blueprints as bp
from harness.workflow import definition as wf

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
# Words that say what every Haskap workflow does, never what sets one apart.
GENERIC = ("working copy", "same environment", "local environment", "same machine",
           "local cpu", "in a sandbox")


# Returns: The library file parsed as YAML, without validation.
def _raw() -> dict:
    return yaml.safe_load(bp.LIBRARY.read_text(encoding="utf-8"))


# Every blueprint a person chooses is listed exactly once, in exactly one category, nothing else
# is listed (never a part of a workflow, blueprints.PARTS), the loaded categories keep the
# file's order, and each has a title, a blurb and at least one workflow (Evaluate & Verify holds
# Test in a browser alone; every other category more than one).
def test_every_blueprint_is_in_exactly_one_category():
    from harness.workflow import builtin_workflows

    listed = [t["id"] for c in _raw()["categories"] for t in c["workflows"]]
    assert len(listed) == len(set(listed)), "no workflow in two categories"
    assert sorted(listed) == sorted([*bp.selectable(), *builtin_workflows.listing()]), \
        "each workflow and each workflow made agent by agent once, and nothing else"
    assert not set(listed) & set(bp.PARTS)
    assert "cad-design" in listed, "Design a CAD part is a workflow of the catalogue"
    loaded = bp.library_categories()
    assert [c["id"] for c in loaded] == [c["id"] for c in _raw()["categories"]]
    assert [t["id"] for c in loaded for t in c["workflows"]] == [x for x in listed
                                                                 if x in bp.selectable()]
    assert [t["id"] for c in loaded for t in c["steps_workflows"]] == [
        x for x in listed if x in builtin_workflows.listing()]
    where = {}
    for c in loaded:
        assert c["title"] and c["blurb"] and len(c["workflows"] + c["steps_workflows"]) >= (
            1 if c["id"] == "verify" else 2), c["id"]
        for t in c["workflows"] + c["steps_workflows"]:
            where.setdefault(t["id"], []).append(c["id"])
    assert all(len(v) == 1 for v in where.values()), where
    assert len({c["id"] for c in loaded}) == len(loaded)


# Each card's summary is one sentence of at most 160 characters, its best_for at most 100, its
# limits (when set) at most 100 and its differs text at most 110 after "Different from <name>: ";
# none contains a figure or a trait every workflow shares, the summary is not the blueprint's full
# purpose, and a differs names another workflow.
def test_each_card_is_short_and_says_only_what_sets_it_apart():
    for c in bp.library_categories():
        assert c["blurb"].endswith(".") and len(c["blurb"]) <= 110, c
        for t in c["workflows"] + c["steps_workflows"]:
            summary, best, limits, differs = t["summary"], t["best_for"], t["limits"], t["differs"]
            assert summary.endswith(".") and ". " not in summary and len(summary) <= 160, t
            assert best.endswith(".") and len(best) <= 100, t
            assert not limits or (limits.endswith(".") and len(limits) <= 100), t
            words = " ".join([summary, best, limits, (differs or {}).get("text", "")])
            if differs:
                assert differs["from"] in bp.blueprints() and differs["from"] != t["id"], t
                text = differs["text"]
                assert text[:1].islower() and text.endswith(".") and len(text) <= 110, t
            # No invented runtimes, scores or rankings, and nothing every workflow does.
            assert not re.search(r"\d", words), t
            assert not [g for g in GENERIC if g in words.lower()], t
            # Not the definition's full purpose again: that is View workflow's.
            if t in c["workflows"]:
                assert summary != bp.blueprint(t["id"]).purpose


# The library file is outside the built-in blueprint folder, so it is not loaded as a blueprint.
def test_the_file_is_not_a_blueprint_and_changes_no_blueprint():
    assert bp.LIBRARY.parent != bp.BUILTIN and bp.LIBRARY.suffix == ".yaml"
    assert not list(bp.BUILTIN.glob("library*"))


# A library entry naming no blueprint, a repeated entry (in the same or another category), a
# missing best_for, a category without a title or a blurb, a repeated category id, and a differs
# that names no other blueprint or has no text are refused with the reason.
@pytest.mark.parametrize("change,why", [
    (lambda d: d["categories"][0]["workflows"].append(
        {"id": "no-such-workflow", "summary": "Does nothing.", "best_for": "Nothing."}),
     "'no-such-workflow' is not a blueprint"),
    (lambda d: d["categories"][1]["workflows"].append(dict(d["categories"][0]["workflows"][0])),
     "is listed more than once"),
    (lambda d: d["categories"][0]["workflows"].append(dict(d["categories"][0]["workflows"][0])),
     "is listed more than once"),
    (lambda d: d["categories"][0]["workflows"][0].pop("best_for"), "needs a summary and a best_for"),
    (lambda d: d["categories"][0].pop("title"), "a category needs an id, a title and a blurb"),
    (lambda d: d["categories"][0].pop("blurb"), "a category needs an id, a title and a blurb"),
    (lambda d: d["categories"].append({**d["categories"][0], "workflows": []}),
     "a category id is used more than once"),
    (lambda d: d["categories"][0]["workflows"][0].update(
        differs={"from": d["categories"][0]["workflows"][0]["id"], "text": "itself."}),
     "differs needs another blueprint and a text"),
    (lambda d: d["categories"][0]["workflows"][0].update(
        differs={"from": "no-such-workflow", "text": "nothing."}),
     "differs needs another blueprint and a text"),
    (lambda d: d["categories"][0]["workflows"][0].update(differs={"from": "implement"}),
     "differs needs another blueprint and a text"),
])
def test_an_entry_that_names_no_blueprint_or_repeats_one_is_refused(tmp_path, change, why):
    data = _raw()
    change(data)
    f: Path = tmp_path / "library.yaml"
    f.write_text(yaml.safe_dump(data, sort_keys=False))
    with pytest.raises(bp.BlueprintError, match=re.escape(why)):
        bp.library_categories(f)


# The UI library (/api/library) serves the categories in order with their blurbs, and each card
# its category, summary, best_for, limits and differs (with the other workflow's name), and keeps
# the full purpose for the workflow page: the page and the backend read one source.
def test_the_library_serves_each_card_its_category_and_words():
    from harness.ui import team

    lib = team.library()
    cats = bp.library_categories()
    assert lib["categories"] == [{"id": c["id"], "title": c["title"], "blurb": c["blurb"],
                                  "ids": [t["id"] for t in c["workflows"] + c["steps_workflows"]]}
                                 for c in cats]
    by = {t["id"]: t for t in lib["workflows"] if t.get("blueprint")}
    by.update({t["id"]: t for t in lib["steps_workflows"] if t.get("steps_workflow")})
    for c in cats:
        for t in c["workflows"] + c["steps_workflows"]:
            card = by[t["id"]]
            assert (card["category"], card["summary"], card["best_for"], card["limits"]) == (
                c["id"], t["summary"], t["best_for"], t["limits"])
            if t["differs"]:
                assert card["differs"] == {**t["differs"],
                                           "from_name": bp.blueprint(t["differs"]["from"]).name}
            else:
                assert card["differs"] is None
            # The full description stays on the card's workflow page.
            if t in c["steps_workflows"]:
                from harness.workflow import builtin_workflows

                assert card["purpose"] == builtin_workflows.get(t["id"])["description"]
                continue
            assert card["purpose"] == bp.blueprint(t["id"]).purpose


# Help's Workflows answer and docs/workflows.md name the catalogue's categories, in its order,
# and the docs table lists each category's workflows as the catalogue does.
def test_help_and_docs_name_the_catalogues_categories():
    cats = bp.library_categories()
    titles = [c["title"] for c in cats]
    html = (ROOT / "harness/ui/index.html").read_text(encoding="utf-8")
    entry = html[html.index("{id: 'workflows', q: 'Workflows'"):]
    entry = entry[:entry.index("links:")]
    at = [entry.find(t) for t in titles]
    assert -1 not in at and at == sorted(at), (titles, at)
    doc = (ROOT / "docs/workflows.md").read_text(encoding="utf-8")
    doc = doc[doc.index("## Workflows page"):]
    doc = doc[:doc.index("\n## ", 1)]
    rows = re.findall(r"^\| \*\*(.+?)\*\* \| (.+?) \|$", doc, re.MULTILINE)
    from harness.workflow import builtin_workflows

    names = {b.id: b.name for b in bp.blueprints().values() if b.id not in bp.PARTS}
    names.update({k: w["name"] for k, w in builtin_workflows.listing().items()})
    assert rows == [(c["title"], ", ".join(names[t["id"]]
                                           for t in c["workflows"] + c["steps_workflows"]))
                    for c in cats]


# A stack across three categories is checked as any stack is, composes, and every workflow not
# in it can still be added (a part of a workflow never: it is an option or Haskap's).
def test_categories_do_not_limit_what_a_stack_combines():
    where = {t["id"]: c["id"] for c in bp.library_categories() for t in c["workflows"]}
    ids = ["evidence-research", "long-horizon", "browser-validation", "independent-review"]
    assert len({where[x] for x in ids if x in where}) == 3
    v = bp.view(ids)
    assert v["ok"] and not v["problems"] and not any(c["problem"] for c in v["components"]), v
    assert sorted(a["id"] for a in v["available"]) == sorted(set(bp.selectable()) - set(ids))
    assert bp.compose(ids).ok


# A definition saved before the categories were rearranged and reworded still validates as it
# was saved (so a run that recorded it resumes): every blueprint's sha256 and the definition's
# plan digest stay the same when library.yaml changes.
# Two definition shapes spanning the structural variety (a pipeline and composed loops); the
# sha256/digest invariant is shape-independent, so these cover the library-reshuffle property.
@pytest.mark.parametrize("ids", [
    ["prepare", "test-design", "implement", "independent-review"],
    ["long-horizon", "quality-refinement", "independent-review"],
])
def test_a_saved_definition_survives_a_change_of_categories(tmp_path, monkeypatch, ids):
    trial = load_config(CONFIG, mode="trial")
    saved = json.loads(json.dumps(wf.default_definition(trial, CONFIG, ids)))
    sha = {b.id: b.sha256() for b in bp.blueprints().values()}
    data = _raw()
    moved = copy.deepcopy(data)
    # Every category reversed, retitled and reworded, every card reworded.
    moved["categories"] = list(reversed(moved["categories"]))
    for c in moved["categories"]:
        c["title"] += " (renamed)"
        c["blurb"] = "Reworded."
        c["workflows"] = list(reversed(c["workflows"]))
        for t in c["workflows"]:
            t.update(summary="Reworded.", best_for="Anything.", limits="None.")
    f = tmp_path / "library.yaml"
    f.write_text(yaml.safe_dump(moved, sort_keys=False))
    monkeypatch.setattr(bp, "LIBRARY", f)
    assert all(c["title"].endswith("(renamed)") for c in bp.library_categories())
    assert {b.id: b.sha256() for b in bp.blueprints().values()} == sha
    assert wf.validate(copy.deepcopy(saved), trial, CONFIG) == saved
