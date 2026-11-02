# tests/planning/test_author_illustrator_profiles.py
# Purpose: Checks Author and Illustrator catalogue registration, defaults and Designer availability.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.catalog import enforcement, protocols
from harness.runtime import agent_profiles as ap
from harness.workflow import designer


def test_profiles_follow_documentation_with_declared_settings_and_separate_tool_needs():
    ids = list(ap.ORDER)
    assert ids[ids.index("documentation") + 1:ids.index("documentation") + 3] == ["author", "illustrator"]
    author, illustrator = ap.BY_ID["author"], ap.BY_ID["illustrator"]
    assert (author.communication, author.interrupts) == ("handoffs", "notifies")
    assert (illustrator.communication, illustrator.interrupts) == ("handoffs", "silent")
    assert protocols.SLOT_PROTOCOLS["author"] == protocols.SLOT_PROTOCOLS["illustrator"] == "writer"
    assert enforcement.EXECUTORS["writing.author"].host_needs != enforcement.EXECUTORS[
        "pipeline.build"].host_needs
    assert "tectonic" in enforcement.EXECUTORS["writing.author"].host_needs
    assert "diagrams" in enforcement.EXECUTORS["writing.illustrator"].host_needs


def test_author_and_illustrator_are_available_to_designer_with_source_kinds():
    text = designer.catalogue_text()
    assert "author" in text and "illustrator" in text
    for kind in ("latex-source", "diagram-source", "figure-source"):
        assert kind in text
