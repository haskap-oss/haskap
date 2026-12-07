# tests/planning/test_artifact_kinds.py
# Purpose: Checks artifact-kind declarations and viewer formats (harness.entries.kinds).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.entries import kinds as artifacts

ANCHORS = {"part", "drawing", "text-range", "none"}


def test_every_kind_has_valid_self_declarations():
    # No kind declares a special check (the catalog's host runs the same general checks on
    # every kind).
    for kind in artifacts.kinds().values():
        assert kind.anchor in ANCHORS
        assert not hasattr(kind, "check")
        assert kind.reviewer in {"", "code"}
        assert not kind.from_ or artifacts.get(kind.from_) is not None
        assert isinstance(kind.live, bool) and isinstance(kind.follows, bool)
        assert artifacts.viewable(kind.id) is (kind.media in artifacts.VIEWER_FORMATS)
    assert artifacts.get("annotations").produced_by == "haskap"
    assert artifacts.get("cad-model").media == "model/step"
    assert artifacts.get("cad-model").anchor == "part"
    assert artifacts.get("paper").from_ == "latex-source"
    assert artifacts.get("paper").follows
    assert artifacts.get("paper").element_map == "synctex"
