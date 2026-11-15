# tests/documents/test_frames.py
# Purpose: Checks Haskap's frames of a video result (harness.documents.frames, its driver run
#   confined with Haskap's own pinned FFmpeg): a few PNG frames spread over the video's
#   length, a file that is not a video refused, and the reviewer of another model family
#   shown the frames of a video result as pictures.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The video is made here by the same pinned FFmpeg (a test pattern), so nothing else is
# needed; the tests are skipped where Haskap's FFmpeg is not installed.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.documents import frames
from harness.runtime import toolchains


def _ready() -> bool:
    from tests.documents.test_deck_preview import _confined_ok

    return toolchains.ffmpeg() is not None and _confined_ok()


pytestmark = pytest.mark.skipif(not _ready(), reason="Haskap's FFmpeg or confinement is missing")


def _video(path: Path, seconds: int = 6) -> Path:
    subprocess.run([str(toolchains.ffmpeg()), "-hide_banner", "-loglevel", "error", "-f",
                    "lavfi", "-i", f"testsrc=size=320x240:rate=10:duration={seconds}",
                    "-pix_fmt", "yuv420p", "-y", str(path)], check=True, timeout=120)
    return path


def test_frames_are_spread_over_the_video(tmp_path):
    clip = _video(tmp_path / "clip.mp4")
    got = frames.take(clip, tmp_path / "frames")
    assert got["ok"], got
    assert abs(got["seconds"] - 6) < 0.2
    assert [f["file"] for f in got["frames"]] == [f"frame-0{k}.png" for k in range(1, 5)]
    assert [f["at"] for f in got["frames"]] == pytest.approx([0.75, 2.25, 3.75, 5.25], abs=0.05)
    for f in got["frames"]:
        assert (tmp_path / "frames" / f["file"]).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_a_file_that_is_not_a_video_gives_no_frames(tmp_path):
    (tmp_path / "x.mp4").write_bytes(b"not a video at all")
    got = frames.take(tmp_path / "x.mp4", tmp_path / "frames")
    assert not got["ok"] and "length" in got["error"]


def test_the_reviewer_is_shown_a_videos_frames(tmp_path):
    from harness.checks import review

    clip = _video(tmp_path / "video.mp4")
    shown, text, images = review.material(
        [{"name": "video", "kind": "video", "node": "make", "path": str(clip)}], True, [])
    assert [m for m, _ in images] == ["image/png"] * 4
    assert shown[0].picture and shown[0].facts["seconds"] == pytest.approx(6, abs=0.2)
    assert "pictures 1 to 4" in text and "0.75 s" in text
    # A model that takes no pictures is given the facts.
    _shown, text, images = review.material(
        [{"name": "video", "kind": "video", "node": "make", "path": str(clip)}], False, [])
    assert images == [] and "facts" in text
