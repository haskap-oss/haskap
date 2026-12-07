# tests/entries/test_output_kinds.py
# Purpose: Checks the output kinds catalog entries produce as files of their own (pdf,
#   image including SVG and WebP pictures, audio, video): a workflow step may declare each,
#   each has a viewer, and a file is accepted only when it starts as its format does
#   (harness.entries.kinds.check_file); Haskap's own kinds stay Haskap's.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.entries import kinds as artifacts

GOOD = {
    ("pdf", "a.pdf"): b"%PDF-1.7\n...",
    ("image", "a.svg"): b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg"/>',
    ("image", "b.svg"): b"\xef\xbb\xbf  <svg viewBox='0 0 1 1'></svg>",
    ("image", "a.webp"): b"RIFF\x10\x00\x00\x00WEBPVP8 ",
    ("image", "a.png"): b"\x89PNG\r\n\x1a\n....",
    ("audio", "a.wav"): b"RIFF\x24\x00\x00\x00WAVEfmt ",
    ("audio", "a.mp3"): b"ID3\x04\x00....",
    ("audio", "b.mp3"): b"\xff\xfb\x90\x64....",
    ("audio", "a.ogg"): b"OggS\x00\x02....",
    ("audio", "a.flac"): b"fLaC\x00\x00\x00\x22",
    ("audio", "a.m4a"): b"\x00\x00\x00\x20ftypM4A ",
    ("video", "a.mp4"): b"\x00\x00\x00\x18ftypmp42",
    ("video", "a.mov"): b"\x00\x00\x00\x14ftypqt  ",
    ("video", "a.webm"): b"\x1a\x45\xdf\xa3\x9f\x42\x86",
}
BAD = {
    ("pdf", "a.pdf"): b"<html>not a pdf</html>",
    ("image", "a.svg"): b"<html><body>no picture</body></html>",
    ("image", "a.webp"): b"RIFF\x24\x00\x00\x00WAVEfmt ",
    ("audio", "a.wav"): b"RIFF\x10\x00\x00\x00WEBPVP8 ",
    ("audio", "a.mp3"): b"plain text",
    ("audio", "a.ogg"): b"fLaC....",
    ("audio", "a.m4a"): b"\x00\x00\x00\x20moov....",
    ("video", "a.mp4"): b"\x1a\x45\xdf\xa3....",
    ("video", "a.webm"): b"\x00\x00\x00\x18ftypmp42",
}


@pytest.mark.parametrize("kind,name", sorted(GOOD))
def test_a_file_that_starts_as_its_format_does_is_accepted(tmp_path, kind, name):
    p = tmp_path / name
    p.write_bytes(GOOD[(kind, name)])
    assert artifacts.check_file(kind, p) == ""


@pytest.mark.parametrize("kind,name", sorted(BAD))
def test_a_file_that_does_not_is_refused(tmp_path, kind, name):
    p = tmp_path / name
    p.write_bytes(BAD[(kind, name)])
    assert "is not" in artifacts.check_file(kind, p)


@pytest.mark.parametrize("kind,name", [("pdf", "a.png"), ("audio", "a.mp4"),
                                       ("video", "a.wav")])
def test_a_file_of_another_format_is_refused(tmp_path, kind, name):
    p = tmp_path / name
    p.write_bytes(b"\x00" * 16)
    assert "expected" in artifacts.check_file(kind, p)


def test_a_step_may_declare_them_and_each_has_a_viewer():
    for kid in ("pdf", "image", "audio", "video"):
        assert artifacts.agent_output_problem(kid) == "", kid
        assert artifacts.viewable(kid), kid
    assert artifacts.words("pdf") == "a PDF" and artifacts.words("audio") == "an audio"
    # A Mermaid or Graphviz diagram Haskap draws and maps to its source stays Haskap's.
    assert artifacts.agent_output_problem("diagram") != ""
