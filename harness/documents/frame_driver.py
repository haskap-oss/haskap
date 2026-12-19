# harness/documents/frame_driver.py
# Purpose: Takes a few still frames from a video with Haskap's own pinned FFmpeg, evenly
#   spread over its length, as PNG pictures; standard library only.
# Used by: run confined by harness.documents.frames (a copy: [python, -I, -S, -B,
#   haskap_frame_driver.py], the request as JSON on stdin); tests/documents/test_frames.py.
#
# The video is untrusted: this process lowers its own limits first (CPU seconds, memory,
# largest file; FFmpeg, which it starts, inherits them), FFmpeg is given the file as one
# argument after "-i" with no protocol but "file" and no network (the confinement has none
# either), on one thread (its threads would each reserve memory past the limit), and its
# output is bounded. The request: {"ffmpeg": <program>, "video": <file>,
# "out": <folder>, "count": int, "width": px, "limits": [cpu s, memory MB, file MB]}. The
# answer is the last line on stdout: RESULT_MARK and JSON {"ok", "error", "seconds",
# "frames": [{"file", "at"}]}.

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys

RESULT_MARK = "HASKAP_FRAMES_RESULT "
MAX_COUNT = 8


def _limit(limits) -> None:
    if sys.platform == "win32":
        # Windows has no rlimits: a jail's job object holds its memory and processes
        # (windows_sandbox.Limits); CPU time and file size are not limited there.
        return
    import resource

    try:
        cpu, mem, fsize = (int(x) for x in limits)
    except (TypeError, ValueError):
        cpu, mem, fsize = 120, 2048, 64
    signal.signal(signal.SIGXCPU, lambda *_: os._exit(128 + signal.SIGXCPU))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    for which, value in ((resource.RLIMIT_AS, mem * 1024 * 1024),
                         (resource.RLIMIT_FSIZE, fsize * 1024 * 1024), (resource.RLIMIT_CORE, 0)):
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            pass


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
                          env={"PATH": "/usr/bin:/bin"})


# Returns: The video's length in seconds as FFmpeg reads it from the file, or None.
def duration(ffmpeg: str, video: str) -> float | None:
    proc = _run([ffmpeg, "-hide_banner", "-nostdin", "-protocol_whitelist", "file",
                 "-i", video])
    m = re.search(r"Duration: (\d+):(\d{2}):(\d{2}(?:\.\d+)?)", proc.stderr)
    if not m:
        return None
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def handle(req: dict) -> dict:
    ffmpeg, video, out = str(req.get("ffmpeg")), str(req.get("video")), str(req.get("out"))
    count = max(1, min(MAX_COUNT, int(req.get("count") or 4)))
    width = max(160, min(1280, int(req.get("width") or 640)))
    seconds = duration(ffmpeg, video)
    if not seconds or seconds <= 0:
        return {"ok": False, "error": "FFmpeg could not read the video's length."}
    os.makedirs(out, exist_ok=True)
    frames, said = [], ""
    for k in range(count):
        at = round(seconds * (k + 0.5) / count, 3)
        name = f"frame-{k + 1:02d}.png"
        proc = _run([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
                     "-threads", "1", "-filter_threads", "1",
                     "-protocol_whitelist", "file", "-ss", str(at), "-i", video,
                     "-frames:v", "1", "-vf", f"scale={width}:-2", "-y",
                     os.path.join(out, name)])
        if proc.returncode == 0 and os.path.isfile(os.path.join(out, name)):
            frames.append({"file": name, "at": at})
        else:
            said = (proc.stderr or "").strip()[-300:]
    if not frames:
        return {"ok": False, "error": "FFmpeg took no frame from the video"
                + (f": {said}" if said else ".")}
    return {"ok": True, "seconds": round(seconds, 3), "frames": frames}


def main() -> int:
    req = json.loads(sys.stdin.read() or "{}")
    _limit(req.get("limits"))
    try:
        answer = handle(req)
    except Exception as exc:  # noqa: BLE001 - an untrusted file may break anything
        answer = {"ok": False, "error": f"Its frames could not be taken ({type(exc).__name__})."}
    sys.stdout.write(RESULT_MARK + json.dumps(answer) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
