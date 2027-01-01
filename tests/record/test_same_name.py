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


# Collision checks use the name that will actually be saved, including a wider number.
def test_numbered_uploads_make_room_for_two_digits():
    name = "a" * 113 + ".tar.gz"
    taken = [name, *["A" * 109 + f" ({n}).tar.gz" for n in range(1, 10)]]
    assert same_name.free_name(name, taken, limit=120) == "a" * 108 + " (10).tar.gz"
    assert same_name.free_name(name, taken) == "a" * 113 + " (1).tar.gz"
    assert same_name.fit("b" * 150 + " (4).csv", 120) == "b" * 112 + " (4).csv"
    assert same_name.fit("c" * 150 + ".env.example", 120).endswith(".env.example")


# A name whose number its rule would not find again (a line break, a space before it) has a free one too.
@pytest.mark.parametrize("name", ["a\nb" + "c" * 30 + ".txt", "a" * 30 + " .txt", "a" * 30 + "\n", "\n" * 9])
def test_a_long_name_with_a_line_break_gets_a_free_one(name):
    taken: list[str] = []
    for _ in range(12):
        free = same_name.free_name(name, taken, limit=12)
        assert free not in taken and len(free) <= 12
        taken.append(free)


def test_asking_about_a_same_named_upload_is_on_until_turned_off(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    assert same_name.ask_on_upload() is True
    assert same_name.set_ask_on_upload(False) == {"ask_same_name": False}
    assert same_name.ask_on_upload() is False
    same_name.set_ask_on_upload(True)
    assert same_name.ask_on_upload() is True
    with pytest.raises(TypeError):
        same_name.set_ask_on_upload("no")
