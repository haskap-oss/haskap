# tests/sources/test_library.py
# Purpose: Checks the source registry's declarations: each pinned by its digest or marked
#   unverified, with its licence, terms and kind.
# Used by: pytest focused source-library runs.

from __future__ import annotations

import re

import pytest

from harness.sources import library as library_mod


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_LAYOUT", "xdg")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    return tmp_path


def test_registry_entries_are_pinned_or_marked_unverified(library):
    rows = library_mod.declarations()
    assert rows
    for row in rows:
        assert row["sha256"] == "unverified" or re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
        assert row["licence"] and row["terms_url"] and row["kind"]
