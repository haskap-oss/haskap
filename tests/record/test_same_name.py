# tests/record/test_same_name.py
# Purpose: Checks the rule for a name already taken (harness.record.same_name): "name (n).ext"
#   with the lowest free n, multi-part extensions kept together ("data (1).tar.gz"), names
#   compared without regard to case, a name already numbered numbered from its own stem; and the
#   setting that asks about a same-named upload, on by default.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.record import same_name


def test_the_next_free_number_keeps_multi_part_extensions_and_ignores_case():
    assert same_name.split("data.tar.gz") == ("data", ".tar.gz")
    assert same_name.split("budget.xlsx") == ("budget", ".xlsx")
    assert same_name.split("README") == ("README", "")
    assert same_name.split(".env") == (".env", "")
    assert same_name.free_name("budget.xlsx", []) == "budget.xlsx"
    assert same_name.free_name("budget.xlsx", ["budget.xlsx"]) == "budget (1).xlsx"
    assert same_name.free_name("Budget.XLSX", ["budget.xlsx", "BUDGET (1).xlsx"]) == \
        "Budget (2).XLSX"
    assert same_name.free_name("budget.xlsx", ["budget.xlsx", "budget (2).xlsx"]) == \
        "budget (1).xlsx"
    assert same_name.free_name("data.tar.gz", ["data.tar.gz"]) == "data (1).tar.gz"
    assert same_name.free_name("data.TAR.XZ", ["DATA.tar.xz"]) == "data (1).TAR.XZ"
    assert same_name.free_name("notes", ["notes"]) == "notes (1)"
    # A name already numbered is numbered from its own stem.
    assert same_name.free_name("budget (1).xlsx", ["budget.xlsx", "budget (1).xlsx"]) == \
        "budget (2).xlsx"


def test_asking_about_a_same_named_upload_is_on_until_turned_off(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    assert same_name.ask_on_upload() is True
    assert same_name.set_ask_on_upload(False) == {"ask_same_name": False}
    assert same_name.ask_on_upload() is False
    same_name.set_ask_on_upload(True)
    assert same_name.ask_on_upload() is True
    with pytest.raises(ValueError):
        same_name.set_ask_on_upload("no")
