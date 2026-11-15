# tests/planning/test_artifact_kinds.py
# Purpose: Checks artifact-kind declarations, viewer formats and the check/review policy (the
#   loop engine's own checks by kind, LOOP_ENGINE_CHECKS).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.workflow import artifacts

ANCHORS = {"part", "drawing", "text-range", "none"}
CHECKS = {"", "cad", "proofs", "latex", "diagram", "figure"}
REVIEWERS = {"", "code", "cad_view"}


def test_every_kind_has_valid_self_declarations():
    # No kind declares a special check or reviewer: the loop engine's own table holds its
    # checks (the catalog's host runs the same general checks on every kind).
    assert set(artifacts.LOOP_ENGINE_CHECKS.values()) <= CHECKS
    assert set(artifacts.LOOP_ENGINE_REVIEWERS.values()) <= REVIEWERS
    assert all(artifacts.get(k) is not None for k in artifacts.LOOP_ENGINE_CHECKS)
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
    assert artifacts.get("cad-drawing").from_ == "cad-model"
    assert artifacts.get("cad-drawing").follows
    assert artifacts.get("paper").element_map == "synctex"


def test_view_serialises_links_and_known_formats_without_new_ui_code():
    rows = {row["id"]: row for row in artifacts.view()}
    assert rows["cad-drawing"]["from"] == "cad-model"
    assert rows["cad-drawing"]["viewable"]
    assert rows["browser-screenshots"]["viewable"]
    assert rows["paper"]["viewable"]
    assert not rows["cad-source"]["viewable"], "unknown formats stay under Files"
    assert rows["cad-model"]["check"] == "cad"
    assert rows["cad-model"]["reviewer"] == "cad_view"


def test_check_and_code_review_policy_comes_from_kinds_not_workflow_identity():
    cad_steps = [{"mode": "write", "outputs": [{"kind": "cad-model"}]}]
    assert artifacts.checks_for(cad_steps) == {"cad"}
    assert not artifacts.code_review_required(cad_steps)

    ordinary = [{"mode": "write", "outputs": [{"kind": "candidate"}]}]
    assert artifacts.code_review_required(ordinary)
    mixed = [*cad_steps, *ordinary]
    assert artifacts.checks_for(mixed) == {"cad"}
    assert artifacts.code_review_required(mixed)

    assert artifacts.code_review_required([{"mode": "write", "outputs": []}])
    assert not artifacts.code_review_required([{"mode": "review", "outputs": []}])
    assert artifacts.checks_for([{"mode": "write", "outputs": [{"kind": "security-findings"}]}]) \
        == {"proofs"}
