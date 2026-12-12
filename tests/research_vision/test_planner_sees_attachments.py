# tests/research_vision/test_planner_sees_attachments.py
# Purpose: Checks that only models that read images can be Haskap, that an attached path stays inside the attached files, and what is refused at upload.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Checked: the spec profile (Haskap's) needs vision in the editor and the recommended setup; a
# tool's @attachments/ path never reaches outside the conversation's attached files; an
# unsupported file is refused at upload with the one sentence.

from __future__ import annotations

import json

import pytest

from harness.documents import attachments as att
from tests.support.documents_world import (  # readers_fixture: the `readers` fixture
    make_docx,
    make_pdf,
    readers_fixture,  # noqa: F401
)
from tests.support.vision_world import routes

GLM = "glm-coding/glm-5.3"

# ------------------------------------------------------------- vision lock

# Agent profiles refuses a model that cannot read images for Haskap, with one
# sentence, and the recommended setup never places one there (GLM is connected, Claude too).
def test_the_task_planner_takes_only_models_that_read_images_in_the_editor_and_the_defaults():
    from harness.runtime import agent_profiles as ap
    from harness.runtime import profile_defaults as pd

    rts = routes("glm-coding", "anthropic")
    with pytest.raises(ap.SelectionRefused) as refused:
        ap.save("spec", {"route": "glm-coding", "model": GLM}, [], rts=rts)
    assert "Haskap needs image input; this model does not offer it." in str(
        refused.value.problems)
    proposed = next(a for a in pd.for_profiles(rts, saved={}, evidence=False)["agents"]
                    if a["id"] == "spec")["proposed"]
    assert proposed and not any(e["model"].startswith("glm") for e in proposed), proposed
    only_glm = next(a for a in pd.for_profiles(routes("glm-coding"), saved={},
                                               evidence=False)["agents"] if a["id"] == "spec")
    assert not only_glm["proposed"]


# ---------------------------------------------------------------- pictures

# --------------------------------------------------------------- documents

# A path outside the attached files, or one the conversation does not have, is refused.
def test_an_attached_path_outside_the_attached_files_is_refused(tmp_path):
    from harness.runtime import tool_paths

    folder = tmp_path / "view"
    (folder / "att-0000000000000001").mkdir(parents=True)
    (folder / "att-0000000000000001" / "a.csv").write_text("x\n1\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("no", encoding="utf-8")
    ok = tool_paths.attached_file("@attachments/att-0000000000000001/a.csv", str(folder))
    assert ok == (folder / "att-0000000000000001" / "a.csv").resolve()
    for raw in ("@attachments/../secret.txt", "@attachments/att-0000000000000001/../../secret.txt",
                f"@attachments/{tmp_path / 'secret.txt'}"):
        assert str(tool_paths.attached_file(raw, str(folder))).startswith("!"), raw
    assert str(tool_paths.attached_file("@attachments/x.csv", "")).startswith("!")
    assert tool_paths.attached_file("data/a.csv", str(folder)) is None


# ----------------------------------------------------------------- upload

# An unsupported file is refused at upload with the one sentence listing what is supported and
# the limits; while the document readers are missing, a Word file is refused with the setup
# clause and a PDF is still taken.
def test_an_unsupported_type_is_refused_at_upload_with_the_sentence(tmp_path, monkeypatch):
    limits = att.Limits()
    for name, data in (("song.mp3", b"ID3\x03\x00\x00\x00" + bytes(64)),
                       ("tool.exe", b"MZ\x90\x00" + bytes(64)),
                       ("bundle.tar", bytes(512))):
        with pytest.raises(att.AttachmentError) as refused:
            att.create(tmp_path, name, data, limits)
        said = str(refused.value)
        assert said.startswith(f"{name} cannot be attached: Haskap reads pictures"), said
        assert "up to 20 MB a file and 5 files a message" in said
        assert said.count(".") >= 1 and said.endswith(".")
    monkeypatch.setattr(att, "readers_ready", lambda: False)
    docx = make_docx(tmp_path / "brief.docx").read_bytes()
    with pytest.raises(att.AttachmentError) as refused:
        att.create(tmp_path, "brief.docx", docx, limits)
    assert "need the document readers, which ./setup.sh installs" in str(refused.value)
    assert att.create(tmp_path, "rules.pdf", make_pdf(tmp_path / "r.pdf", ["x"]).read_bytes(),
                      limits)["kind"] == "pdf"
    assert json.dumps(att.kinds_view(limits)["needs_readers"]) == json.dumps(
        [".docx", ".odt", ".xlsx", ".xlsm", ".ods"])
