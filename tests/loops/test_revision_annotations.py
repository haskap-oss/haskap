# tests/loops/test_revision_annotations.py
# Purpose: Checks read-only report steps receive the complete recorded Preview revision packet.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from harness.loop import steps


def test_revision_packet_reaches_a_read_only_report_step(tmp_path):
    note = {"id": "note-1", "text": "Correct the lid dimension",
            "anchors": [{"artifact": "art-1", "version": 2, "kind": "drawing",
                         "crop": {"x": 10, "y": 20, "width": 160, "height": 110},
                         "resolved_elements": [{"id": "lid", "label": "Lid thickness"}]}]}
    instructions = "The person's revision plan and every Preview annotation.\n" + str(note)
    engine = SimpleNamespace(
        config=SimpleNamespace(effective_agent_settings={}),
        phase=SimpleNamespace(steps={"report": {
            "id": "report", "mode": "read", "outputs": [{"kind": "document"}]}}),
        doc={"artifacts": {"steps": {}}, "candidates": []}, facts={},
        handed={"revision": {"instructions": instructions, "annotations": [note], "findings": ""}},
    )
    st = SimpleNamespace(step="report")
    said = "\n".join(steps.assignment_words(engine, "report", st))
    assert "REVISION REQUESTED" in said
    assert "revision plan and every Preview annotation" in said
    assert "Correct the lid dimension" in said
    assert "Lid thickness" in said
