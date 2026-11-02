# tests/planning/test_workflow_arrangement.py
# Purpose: Checks the custom-workflow arrangement sidecar: validation, persistence, ordering, deletion and damage recovery.
# Used by: pytest (scripts/run_tests.py collects it).
# The store is isolated by tests/conftest.py. These tests use workflow ids only: arrangement
# never reads or writes an executable workflow record.

from __future__ import annotations

import json
import stat

import pytest

from harness.workflow import workflow_arrangement as arrangement

A = "cw-aaaaaaaaaa"
B = "cw-bbbbbbbbbb"
C = "cw-cccccccccc"
D = "cw-dddddddddd"
E = "cw-eeeeeeeeee"


# Creating and renaming collapse whitespace and persist a private schema-1 sidecar. Collapsed
# state survives a fresh read; workflows absent from every category are Uncategorized.
def test_create_rename_persistence_and_mode():
    category = arrangement.create_category("  Research\n   notes  ")
    assert arrangement.CATEGORY_ID_RE.fullmatch(category["id"])
    assert category == {"id": category["id"], "name": "Research notes", "collapsed": False,
                        "workflows": []}
    cid = category["id"]
    assert arrangement.rename_category(cid, "  Reviewed   work ")["name"] == "Reviewed work"
    assert arrangement.set_collapsed(cid, True)["collapsed"] is True

    path = arrangement.store_path()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["schema"] == 1 and saved["categories"][0]["id"] == cid
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    got = arrangement.read_all([A, B])
    assert got == {"categories": [{"id": cid, "name": "Reviewed work", "collapsed": True,
                                   "workflows": []}],
                   "uncategorized": [A, B], "uncategorized_collapsed": False, "category_problem": ""}
    assert arrangement.set_collapsed("uncategorized", True)["collapsed"] is True
    assert arrangement.read_all([A, B])["uncategorized_collapsed"] is True


# Names are 1–80 collapsed characters and unique case-insensitively; invalid values and
# non-boolean collapsed states do not change the saved arrangement.
@pytest.mark.parametrize("name", [None, 7, "", " \n\t ", "x" * 81])
def test_name_and_collapse_validation(name):
    category = arrangement.create_category("Alpha")
    before = arrangement.store_path().read_text(encoding="utf-8")
    with pytest.raises(arrangement.ArrangementError):
        arrangement.create_category(name)
    assert arrangement.store_path().read_text(encoding="utf-8") == before
    with pytest.raises(arrangement.ArrangementError):
        arrangement.create_category(" alpha ")
    with pytest.raises(arrangement.ArrangementError):
        arrangement.rename_category(category["id"], "  ")
    with pytest.raises(arrangement.ArrangementError):
        arrangement.set_collapsed(category["id"], 1)
    assert arrangement.store_path().read_text(encoding="utf-8") == before
    assert arrangement.create_category("x")["name"] == "x"
    assert arrangement.create_category("y" * 80)["name"] == "y" * 80


# Moving and reordering stay within the current group; before=None means the end. Deleting a
# category moves its members to Uncategorized, pruning removes deleted workflows, and a new id
# joins Uncategorized without changing another group.
def test_move_reorder_delete_and_prune():
    assert arrangement.reorder_workflow(B, A) == [B, A]
    assert arrangement.read_all([A, B])["uncategorized"] == [B, A]
    one = arrangement.create_category("One")["id"]
    two = arrangement.create_category("Two")["id"]
    arrangement.move_workflow(A, one)
    arrangement.move_workflow(B, one)
    arrangement.move_workflow(C, two)
    assert arrangement.reorder_workflow(B, A) == [B, A]
    assert arrangement.reorder_workflow(B) == [A, B]
    with pytest.raises(arrangement.ArrangementError):
        arrangement.reorder_workflow(A, C)
    with pytest.raises(KeyError):
        arrangement.move_workflow(A, "cwc-0000000000")

    arrangement.move_workflow(A, "")
    got = arrangement.read_all([A, B, C, D])
    assert got["categories"][0]["workflows"] == [B]
    assert got["uncategorized"] == [A, D]
    assert arrangement.reorder_workflow(D, A) == [D, A]
    deleted = arrangement.delete_category(two)
    assert deleted["moved"] == [C]
    assert arrangement.read_all([A, B, C, D])["uncategorized"] == [D, A, C]

    arrangement.prune([A, C])
    got = arrangement.read_all([A, C, E])
    assert got["categories"][0]["workflows"] == []
    assert got["uncategorized"] == [A, C, E]
    saved = json.loads(arrangement.store_path().read_text(encoding="utf-8"))
    assert saved["categories"][0]["workflows"] == []
    assert saved["uncategorized"] == [A, C]


# A damaged sidecar reads as empty with a warning but is not moved by a read. The next
# successful write keeps the original aside and atomically starts a usable store.
def test_damaged_sidecar_is_warned_and_set_aside_on_write():
    path = arrangement.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    got = arrangement.read_all([A])
    assert got["categories"] == [] and got["uncategorized"] == [A]
    assert got["category_problem"] == arrangement.CATEGORY_PROBLEM
    assert path.read_text(encoding="utf-8") == "{not json"

    made = arrangement.create_category("Recovered")
    assert made["name"] == "Recovered" and arrangement.read_all([A])["category_problem"] == ""
    kept = list(path.parent.glob(f"{arrangement.STORE_NAME}.damaged-*"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{not json"
    assert stat.S_IMODE(kept[0].stat().st_mode) == 0o600
    assert json.loads(path.read_text(encoding="utf-8"))["schema"] == 1
