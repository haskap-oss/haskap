# harness/documents/frames.py
# Purpose: A few still frames of a video result, evenly spread over its length, taken with
#   Haskap's own pinned FFmpeg (config/toolchains.yaml ffmpeg) run confined and bounded, for
#   the reviewer of another model family (harness.checks.review).
# Used by: harness.checks.review (a video result's pictures), tests/documents/test_frames.py.
#
# A video is untrusted: it is read by one new process tree as the documents driver is
# (harness.documents.confined: Landlock, writing only the folder the frames go to; no
# network; its own CPU, memory and file limits; a wall time), never in Haskap's own process.
# Without Haskap's FFmpeg installed (`./setup.sh install ffmpeg`), there are no frames, and
# the reviewer is shown the video's facts instead.

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULT_MARK = "HASKAP_FRAMES_RESULT "
COUNT = 4


def _limits():
    from harness.runtime.confined_driver import Limits

    return Limits(cpu_seconds=120, memory_mb=2048, wall_seconds=180.0, output_bytes=200_000,
                  file_mb=64)


# Takes ``count`` frames of the video at ``video`` into ``out`` (frame-NN.png), confined.
# Returns: {"ok": True, "seconds", "frames": [{"file", "at"}]} or {"ok": False, "error"}.
def take(video: Path, out: Path, count: int = COUNT) -> dict:
    from harness.runtime import confined_driver as confined
    from harness.runtime import toolchains

    ffmpeg = toolchains.ffmpeg()
    if ffmpeg is None:
        return {"ok": False, "error": "Haskap's own FFmpeg is not installed "
                                      "(./setup.sh install ffmpeg)."}
    video, out = Path(video).resolve(), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    driver = confined.Driver(files=((HERE / "frame_driver.py", "haskap_frame_driver.py"),),
                             python=Path(sys.executable), flags=("-I", "-S", "-B"),
                             shown=(ffmpeg.parent,), mark=RESULT_MARK, name="frames")
    try:
        got = confined.request({"ffmpeg": str(ffmpeg), "video": str(video),
                                "out": str(out.resolve()), "count": count},
                               cwd=out, writable=[out], readable=[video.parent],
                               limits=_limits(), driver=driver)
    except confined.Unavailable as exc:
        return {"ok": False, "error": f"Frames cannot be taken here: {exc}"}
    if not got.get("ok"):
        return {"ok": False, "error": str(got.get("error") or "No frame was taken.")}
    frames = [f for f in got.get("frames") or [] if isinstance(f, dict)
              and isinstance(f.get("file"), str) and "/" not in f["file"]
              and f["file"].startswith("frame-") and (out / f["file"]).is_file()]
    return {"ok": bool(frames), "seconds": got.get("seconds"), "frames": frames,
            **({} if frames else {"error": "No frame was taken."})}
